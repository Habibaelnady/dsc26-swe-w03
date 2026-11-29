
## Tools

- ChatGPT: Used to understand the task requirements, SQLAlchemy models, Alembic migrations, FastAPI implementation, transactions, idempotency, and rate limiting.
- Visual Studio Code: Used to edit the project files.
- PowerShell: Used to run the application, migrations, and tests.

## What AI got wrong

The first suggested Transfer implementation used ForeignKey without importing it. I corrected the import before continuing.

## In my own words

### Why does a transfer to someone else's account return 404 and not 403?

[Write your answer here in your own words.]

### What would happen to a customer if your idempotency record were written in a separate transaction after the transfer?

[Write your answer here in your own words.]
