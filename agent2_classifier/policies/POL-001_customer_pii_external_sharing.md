---
policy_id: POL-001
category: data_handling
applies_to: external_recipients
severity: high
keywords:
  - customer
  - PII
  - personally identifiable
  - address
  - phone number
  - SSN
  - credit card
  - export
  - customer list
patterns:
  - credit_card
  - ssn_us
  - email_list_in_attachment
---
# Customer PII External Sharing

Employees must not share customer PII (names, addresses, payment info,
SSNs, phone numbers) with recipients outside the @company.com domain
without prior approval from the Data Protection Officer.

This policy applies whenever **any** recipient (To, Cc, or Bcc) lies
outside the company domain. If every recipient is internal, this policy
does not apply — even if the message text contains sensitive data.

Examples of violations:
- Forwarding a CSV of customer email addresses to a personal Gmail account.
- Attaching a customer list, leads file, or contact export to an email to
  a partner firm.
- Pasting credit card numbers or SSNs into a thread that includes
  external counsel without DPO sign-off.
- Exporting a database dump of customer records and emailing it
  externally.

Not violations:
- Replying directly to a customer's own email to provide support.
- Aggregated and anonymized statistics that do not identify specific
  individuals.
