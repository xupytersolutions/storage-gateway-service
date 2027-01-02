# Auth module

- Admin bootstrap, login, session, and logout using HTTP-only session cookies.
- Session-bound CSRF token validated on state-changing admin requests together with trusted-Origin checks from `core/csrf.py`.
- Admin identity is added to request state and structured logging context.
