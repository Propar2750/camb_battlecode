# pyright: reportAttributeAccessIssue=false, reportAssignmentType=false, reportIncompatibleVariableOverride=false, reportIncompatibleMethodOverride=false, reportGeneralTypeIssues=false, reportOptionalMemberAccess=false,reportIndexIssue=false, reportUnboundVariable=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportOptionalIterable=false,reportArgumentType=false
"""Bot v6 — Gunner mixin."""

from cambc import Controller


class GunnerMixin:
    """Mixin for gunner unit: auto-target and fire."""

    def _run_gunner(self, ct: Controller):
        """Gunner unit: fire at enemies in range."""
        # get_gunner_target returns the auto-target if one exists
        target = ct.get_gunner_target()
        # if target is not None and ct.can_fire(target):
        #     ct.fire(target)
