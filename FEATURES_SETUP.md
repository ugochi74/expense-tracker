# Finance Tracker Pro — Feature Setup

These features are being developed on the `finance-pro-clean` branch. They are not deployed to the live Render service yet.

## Included in this feature set

1. Expense categories, including per-user category ownership and color labels.
2. Monthly overall and category budgets with spending progress.
3. Financial charts for monthly income/expenses and spending by category.
4. Date-range financial reports.
5. PDF and Excel report downloads.

## Database migration

The SQL migration is:

`migrations/2026_12_finance_features.sql`

It has already been run successfully in the Supabase SQL Editor for this project. Do not run it again unless we intentionally change the migration and provide a new, safe migration.

The migration creates the category and budget tables, adds the category reference to expenses, and prepares tables for later recurring-transaction and profile-setting features. Existing income, expense and plan records are preserved.

## Python dependencies

The requirements file includes:
- `openpyxl` for Excel exports.
- `reportlab` for PDF exports.

## Automated checks

GitHub Actions installs the requirements, checks Python syntax, runs the unit tests in `tests/`, and smoke-tests Flask startup.

## Manual smoke test before production deployment

1. Sign in and confirm existing income, expenses and plans still appear.
2. Create two categories, then add an expense to each category.
3. Confirm category names appear in the expense ledger and reports.
4. Set an overall budget and a category budget for the current month.
5. Confirm budget spending reflects the expenses entered.
6. Open Reports, change the date range, and confirm both charts update.
7. Download both PDF and Excel reports and open the files.

The live `main` branch and production Render service are intentionally unchanged. Deploy this branch only to a separate test service until the manual checks pass.
