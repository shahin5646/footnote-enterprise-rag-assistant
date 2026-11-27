"""Append-only audit ledger package."""

from app.audit.logger import write_audit_event

__all__ = ["write_audit_event"]
