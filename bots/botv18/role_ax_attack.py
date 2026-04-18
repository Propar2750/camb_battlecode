# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v18 — AxAttack mixin: stub.

Spawning logic, role wiring, and behavior are not implemented yet.
"""
from __future__ import annotations

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Optional

from cambc import Controller


class AxAttackMixin:
    """Mixin for ax_attack role — stub, behavior TBD."""

    def _run_ax_attack(self, ct: Controller):
        """Stub entry point. No behavior implemented."""
        return
