
## Tools

- ChatGPT: Used to understand the task requirements, SQLAlchemy models, Alembic migrations, FastAPI implementation, transactions, idempotency, and rate limiting.
- Visual Studio Code: Used to edit the project files.
- PowerShell: Used to run the application, migrations, and tests.

## What AI got wrong

The first suggested Transfer implementation used ForeignKey without importing it. I corrected the import before continuing.

## In my own words

### Why does a transfer to someone else's account return 404 and not 403?

Returning 404 instead of 403 prevents users from knowing whether another customer's account actually exists. A 403 would reveal that the account exists but the user is not allowed to access it. Returning 404 hides that information for security and privacy reasons.

### What would happen to a customer if your idempotency record were written in a separate transaction after the transfer?

If the transfer succeeds but the server crashes before saving the idempotency record, the customer might retry the same request. Since the system has no record of the previous request, it could process the transfer again, causing the customer to be charged twice. That's why both the transfer and the idempotency record must be saved in the same database transaction, so either both succeed or neither does.
