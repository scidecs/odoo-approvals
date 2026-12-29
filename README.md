# Document Approvals

Hold any Odoo document until the right people have agreed: quotations, purchase orders, bills, payments, transfers and
every other document with a form. Free, LGPL-3, for Odoo 17, 18, 19 and 20, Community and Enterprise.
Published by [Scidecs](https://www.scidecs.com).

## Install

Copy `scidecs_approvals` into your addons folder, restart Odoo, update the apps list and install **Document Approvals**.
Nothing changes for anyone until there is a rule. The user *Administrator* gets the role *Approvals: Administrator*; give it to others in their user form.

## Set up

1. **Approvals > Configuration > Quick Set-up.** Tick a document, type the amount from which it needs approval and choose
   who approves. A second person can follow from a higher amount.
2. For any other document: **Configuration > Rules > New.** Choose the document type, then the button to hold.
3. Optional: conditions, more steps, a group, a person named on the document, or the requester's manager (needs Employees).

## How it works

- Somebody presses the normal button, such as *Confirm*. If a rule fits, the document is sent for approval instead.
- A band on the document shows the steps, who is asked, and the buttons to approve, refuse, hand over or withdraw.
- After the last approval the app presses the button in the requester's name and with the requester's rights. If Odoo
  refuses, for example because a field is missing, the approval stays and the requester is told why.
- If the amount or a watched field changes, the approval no longer counts. If it changes while people are being asked,
  the next *Approve* sends it again instead of approving something else than was asked.

## What is held, and where

| Way to finish a document | Held |
|---|---|
| The button on the form or in a list | Yes, and the request is sent |
| API calls, imports, wizards and code run by an employee | Yes, with an error that says what to do |
| Writing the status directly | Yes, if the rule lists that status |
| Scheduled jobs, and online payment or signature by a customer who is not signed in as an employee | Only with *Also Hold Automatic and Customer Steps* |
| SQL on the database | No |

Some statuses are worked out by Odoo itself, such as *Done* on a transfer. They can be held at the button only.

## Who can do what

| | Employee | Approvals: Administrator |
|---|---|---|
| Ask for approval on a document they may edit | yes | yes |
| Approve or refuse | when asked, or as a stand-in | the same: administrators can't take over somebody's part themselves |
| See requests | their own, and those they were asked about | all, in their companies |
| Hand a request over | their own part | anyone's, for example when someone has left |
| Withdraw | what they asked for | any |
| Rules | no | yes |

Requests can't be edited or deleted by anyone on the screens or through the API. People can't approve their own request
unless the rule allows it, also not as a stand-in.

## Limits to know about

- Changes to a document after it was confirmed are not held. Use Odoo's own lock settings for that.
- An approval has no end date. It counts as long as the amount and the watched fields stay the same.
- *Pay* on a vendor bill makes and posts the payment in one step, so it can't wait. With a rule for payments, create them
  under Vendors > Payments.
- If several rules fit one document, only the first in the list counts.
- A condition on the status itself, such as *Status is Quotation*, can open a way round the rule. Use other fields.
- Approvers get Odoo's normal activity and its email. There is no approval by replying to an email.
- An employee who opens the customer link of a quotation in a private window looks like the customer to Odoo.
  Switch on *Also Hold Automatic and Customer Steps* if quotations can be signed online.
- Every person in a group step gets an activity. Use a small group.

## Development

`scripts/make_series.py <17|18|19|20> <dest>` writes the module for one Odoo version. The tests need Sales, Purchase,
Inventory and Employees for the real documents, and run without them for the rest.

## Usage reporting and update alerts

After an install or upgrade from Apps, an administrator is asked once for an email or phone number for update alerts and
set-up help. *Skip* sends no contact details and is not asked again.

The app checks once a day for updates and critical fixes and shows them in *Approvals > Updates & Alerts*. The daily report
contains an install ID, the Odoo address, company names and country, Odoo and app versions, user counts,
record counts for this app and an alert contact if you entered one. Never documents, amounts, names of people, reasons or the content of a request.
Turn it off on the same screen. Each administrator gets one to-do per new version, removed after the upgrade.
