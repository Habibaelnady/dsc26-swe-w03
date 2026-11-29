
"""Rawaj Pay transfer API."""

import math
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.db import make_engine, make_session_factory
from app.models import Account, Base, IdempotencyRecord, Transfer
from app.settings import Settings

class TransferRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_account_id: StrictStr
    to_account_id: StrictStr
    amount_piastres: StrictInt = Field(gt=0)
    memo: StrictStr | None = Field(default=None, max_length=140)

class ProblemException(Exception):
    def __init__(self, status: int, title: str):
        self.status = status
        self.title = title


def problem_response(status: int, title: str, errors=None):
    body = {
        "type": "about:blank",
        "title": title,
        "status": status,
    }

    if errors is not None:
        body["errors"] = errors

    return JSONResponse(
        status_code=status,
        content=body,
        media_type="application/problem+json"
    )


def transfer_to_dict(transfer: Transfer):
    return {
        "id": transfer.id,
        "from_account_id": transfer.from_account_id,
        "to_account_id": transfer.to_account_id,
        "amount_piastres": transfer.amount_piastres,
        "memo": transfer.memo,
        "status": transfer.status,
    }


def create_app(settings: Settings) -> FastAPI:
    app = FastAPI()

    engine = make_engine(settings.database_url)
    app.state.engine = engine

    SessionLocal = make_session_factory(engine)

    buckets = {}

    @app.exception_handler(ProblemException)
    async def handle_problem(request: Request, exc: ProblemException):
        return problem_response(exc.status, exc.title)

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, exc: RequestValidationError):
        errors = []

        for error in exc.errors():
            errors.append({
                "loc": list(error["loc"]),
                "msg": error["msg"],
            })

        return problem_response(
            422,
            "Unprocessable Content",
            errors
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException):
        titles = {
            404: "Not Found",
            405: "Method Not Allowed",
        }

        return problem_response(
            exc.status_code,
            titles.get(exc.status_code, "HTTP Error")
        )


    def authenticate(request: Request):
        authorization = request.headers.get("Authorization", "")
        parts = authorization.split()

        if len(parts) != 2:
            return None

        scheme, token = parts

        if scheme.lower() != "bearer" or not token:
            return None

        return settings.api_tokens.get(token)

    def take_rate_limit_token(customer_id: str):
        now = settings.clock()

        capacity = settings.rate_limit_capacity
        refill_rate = settings.rate_limit_refill_per_second

        if customer_id not in buckets:
            buckets[customer_id] = {
                "tokens": float(capacity),
                "last_time": now,
            }

        bucket = buckets[customer_id]

        elapsed = max(0.0, now - bucket["last_time"])

        bucket["tokens"] = min(
            float(capacity),
            bucket["tokens"] + elapsed * refill_rate
        )

        bucket["last_time"] = now

        if bucket["tokens"] >= 1:
            bucket["tokens"] -= 1
            return None

        if refill_rate > 0:
            retry_after = math.ceil(
                (1 - bucket["tokens"]) / refill_rate
            )
        else:
            retry_after = 1

        return max(1, retry_after)

    @app.middleware("http")
    async def authenticate_and_limit(request: Request, call_next):
        path = request.url.path

        is_account_endpoint = (
            request.method == "GET"
            and path.startswith("/v1/accounts/")
        )

        is_transfer_endpoint = (
            path.startswith("/v1/transfers")
            and (
                request.method == "GET"
                or request.method == "POST"
            )
        )

        protected = is_account_endpoint or is_transfer_endpoint

        if not protected:
            return await call_next(request)

        customer_id = authenticate(request)

        if customer_id is None:
            response = problem_response(401, "Unauthorized")
            response.headers["WWW-Authenticate"] = "Bearer"
            return response

        request.state.customer_id = customer_id

        if request.method == "POST" and path == "/v1/transfers":
            retry_after = take_rate_limit_token(customer_id)

            if retry_after is not None:
                response = problem_response(429, "Too Many Requests")
                response.headers["Retry-After"] = str(retry_after)
                return response

        return await call_next(request)


    @app.get("/v1/accounts/{account_id}")
    def get_account(account_id: str, request: Request):
        customer_id = request.state.customer_id

        with SessionLocal() as session:
            account = session.scalar(
                select(Account).where(
                    Account.id == account_id,
                    Account.owner_id == customer_id
                )
            )

            if account is None:
                raise ProblemException(404, "Not Found")

            return {
                "id": account.id,
                "balance_piastres": account.balance_piastres,
                "currency": account.currency,
            }


    @app.get("/v1/transfers/{transfer_id}")
    def get_transfer(transfer_id: str, request: Request):
        customer_id = request.state.customer_id

        with SessionLocal() as session:
            transfer = session.get(Transfer, transfer_id)

            if transfer is None:
                raise ProblemException(404, "Not Found")

            owned_account_ids = session.scalars(
                select(Account.id).where(
                    Account.owner_id == customer_id,
                    Account.id.in_([
                        transfer.from_account_id,
                        transfer.to_account_id
                    ])
                )
            ).all()

            if not owned_account_ids:
                raise ProblemException(404, "Not Found")

            return transfer_to_dict(transfer)


    @app.post("/v1/transfers", status_code=201)
    def create_transfer(
        data: TransferRequest,
        request: Request
    ):
        customer_id = request.state.customer_id

        idempotency_key = request.headers.get("Idempotency-Key")

        if idempotency_key is None or idempotency_key == "":
            raise ProblemException(400, "Bad Request")

        if data.amount_piastres > settings.max_transfer_piastres:
            raise ProblemException(422, "Unprocessable Content")

        request_body = data.model_dump(exclude_unset=True)

        with SessionLocal() as session:
            existing_record = session.scalar(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.customer_id == customer_id,
                    IdempotencyRecord.key == idempotency_key
                )
            )

            if existing_record is not None:
                if existing_record.request_body != request_body:
                    raise ProblemException(422, "Unprocessable Content")

                response = JSONResponse(
                    status_code=existing_record.response_status,
                    content=existing_record.response_body
                )

                response.headers["Idempotent-Replayed"] = "true"
                return response

            if data.from_account_id == data.to_account_id:
                raise ProblemException(422, "Unprocessable Content")

            source = session.scalar(
                select(Account).where(
                    Account.id == data.from_account_id,
                    Account.owner_id == customer_id
                )
            )

            if source is None:
                raise ProblemException(404, "Not Found")

            destination = session.get(
                Account,
                data.to_account_id
            )

            if destination is None:
                raise ProblemException(422, "Unprocessable Content")

            if source.balance_piastres < data.amount_piastres:
                error_body = {
                    "type": "about:blank",
                    "title": "Conflict",
                    "status": 409,
                }

                session.add(
                    IdempotencyRecord(
                        customer_id=customer_id,
                        key=idempotency_key,
                        request_body=request_body,
                        response_status=409,
                        response_body=error_body,
                    )
                )

                session.commit()

                return JSONResponse(
                    status_code=409,
                    content=error_body,
                    media_type="application/problem+json"
                )

            source.balance_piastres -= data.amount_piastres
            destination.balance_piastres += data.amount_piastres

            transfer = Transfer(
                id=f"trf_{uuid4().hex}",
                from_account_id=data.from_account_id,
                to_account_id=data.to_account_id,
                amount_piastres=data.amount_piastres,
                memo=data.memo,
                status="completed",
            )

            session.add(transfer)
            session.flush()

            response_body = transfer_to_dict(transfer)

            session.add(
                IdempotencyRecord(
                    customer_id=customer_id,
                    key=idempotency_key,
                    request_body=request_body,
                    response_status=201,
                    response_body=response_body,
                )
            )

            session.commit()

            return JSONResponse(
                status_code=201,
                content=response_body
            )

    return app
