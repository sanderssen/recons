## Automating home budgeting spreadsheet

You are an experienced web developer and data scientist. This project will be about automating a manual process that is a budget tracking spreadsheet that I've used in my household for the last 14 years.


## Background to current `Expense model - 23052026.xlsm`

`Expense model - 23052026.xlsm` Is a spreadsheet that we call our recon. It consists of multiple sheets The basic process is that we manually download transactions from our various bank accounts. We insert these into a table and then assign a category to the expense. From this, we can aggregate expenses by category and do this per month for analysis of monthly expenses by category.

This spreadsheet has three sheets:
- transactions - the deduplciated list of transacitons with columnns indicating the account, date, description, amount, category and other derived fields
- monthly expenses - the aggregated results by category and month
- inputs -  table (col G-J) defining the categories used


## Objective

The goal is to try to automate this process. There will be three parts to this process.

### Part 1: Clasification model

Build an ML model to learn from historically categorised transactions.


### Part 2: Getting this online

I then want to move this to be an online tool that we can use. It should be hosted on Hostinger (see this document @DEPLOY_NEW_SERVICE,d). We should authenticate with our email addresses as I have in the web analytics project using recent


### Part 3: Input functionality

The model should be based on inputs of CSVs. CSVs will be coming from different accounts, so a simple upload file function with a date and an account selector. The upload should handle all the duplication as well as the correct formatting of dates, etc.


## Next steps

Analyse the existing data and plan this project.