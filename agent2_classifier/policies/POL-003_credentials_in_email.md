---
policy_id: POL-003
category: security
applies_to: all
severity: high
keywords:
  - password
  - API key
  - secret
  - token
  - credential
  - private key
  - access key
patterns:
  - aws_access_key
  - aws_secret_key
  - generic_api_key
  - private_key_block
  - password_in_url
---
# Credentials in Email

Never share passwords, API keys, AWS access/secret keys, OAuth tokens,
SSH or RSA private keys, or database connection strings containing
embedded credentials in plaintext via email.

This applies to **both internal and external** communication — even an
email to a colleague is a violation. Use the corporate password manager
or secrets vault for credential exchange.

Examples of violations:
- Pasting an `AKIA...` AWS access key into an email body.
- Sharing a `-----BEGIN RSA PRIVATE KEY-----` block as text or attachment.
- Sending a `postgres://user:password@host` connection string with the
  password embedded.
- Forwarding any message containing `api_key=` or `token=` followed by a
  long opaque string.

Not violations:
- Asking a colleague to rotate a credential without including the
  credential itself.
- Linking to a record in the secrets vault (the vault enforces its own
  access controls).
