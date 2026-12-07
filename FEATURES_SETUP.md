# Finance Tracker Pro — Feature Setup

These features are being developed on the `feature/pro-finance-suite` branch. They are not deployed to the live Render service yet.

## Included in this feature set

1. Expense categories, including per-user category ownership and color labels.
2. Monthly overall and category budgets with spending progress.
3. Financial charts for monthly income/expenses and spending by category.
4. Date-range financial reports.
5. PDF and Excel report downloads.

## Required database migration

Before testing or deploying this branch, run the SQL in:

`migrations/2026_12_finance_features.sql`

Run it in the Supabase project's SQL Editor while signed into the correct project. It creates the category and budget tables, adds the category reference to expenses, and enables row-level security policies. Existing income, expense and plan records are preserved.

Do not deploy the feature branch before the migration succeeds. The updated dashboard reads the categories table and expects the `category_id` column on expenses.

## Python dependencies

The requirements file now includes:
- `openpyxl` for Excel exports.
- `reportlab` for PDF exports.

Render will install these on the next deploy from this branch.

## Manual smoke test after migration and deployment

1. Sign in and confirm existing income, expenses and plans still appear.
2. Create two categories, then add an expense to each category.
3. Confirm category names appear in the expense ledger and reports.
4. Set an overall budget and a category budget for the current month.
5. Confirm budget spending reflects the expenses entered.
6. Open Reports, change the date range, and confirm both charts update.
7. Download both PDF and Excel reports and open the files.

The live `main` branch is intentionally unchanged by this work.
