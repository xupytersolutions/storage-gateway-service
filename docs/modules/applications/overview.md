# Applications module

- Tenant applications with slug generation, enabled/disabled status, and public-file policy.
- Scoped API keys (`files:read`, `files:write`, `files:delete`) stored as SHA-256 hashes; plaintext returned only on create/rotate.
- Admin list endpoints support pagination, search, filters, and sorting.
