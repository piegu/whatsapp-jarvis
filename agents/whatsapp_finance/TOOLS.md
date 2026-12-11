# TOOLS.md - Finance Agent

## Google Sheets

- **Service:** Google Sheets API (official, free)
- **Action:** `action_finance_sheets` (from `tasks/catalog.json`)
- **Operations:** read, write, update financial data
- **Credentials:** via google-api-python-client, OAuth configured at workspace level

## Vision for documents

- **Action:** `action_vision`
- **Usage:** analyze receipts, invoices, and financial documents (extract amounts, dates, categories)

## Financial conventions

- Always confirm before modifying financial data.
- Keep track of expenses and income in the user's spreadsheet.
- Use the currency from the local configuration by default.
