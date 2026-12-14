"""Opt-in, single-manager HTTP backend.

Run with python -m audiobook_generator.server on a trusted POSIX host. Use local
storage for SQLite and keep both roots service-owned. The default listener is
loopback only. For remote access use a TLS reverse proxy, exact allowed hosts
and origins, and a strong ETA_AUTH_TOKEN. All token holders share all books,
downloads, destructive operations and provider billing accounts.

The v1 API uses GET /api/auth/status to bootstrap X-ETA-CSRF. Browser writes
also need an allowed Origin. Independent clients can use bearer authentication.
Supply an Idempotency-Key on each create and retry. Job history and output
ownership persist until deletion. Sessions expire on restart, and startup
prunes unused uploads and inspections older than one day. Cancellation gives
workers ten seconds for cleanup before forced termination by default.
"""
