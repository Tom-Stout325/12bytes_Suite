from django.core.exceptions import PermissionDenied

from core.models import BusinessMembership

MANAGEMENT_ROLES = (BusinessMembership.Role.OWNER, BusinessMembership.Role.ADMIN)
EDIT_ROLES = (*MANAGEMENT_ROLES, BusinessMembership.Role.MEMBER)


def equipment_role(request):
    if not hasattr(request, "_equipment_role"):
        request._equipment_role = BusinessMembership.objects.filter(
            business=request.business, user=request.user, is_active=True,
        ).values_list("role", flat=True).first()
    return request._equipment_role


def require_equipment_role(request, roles=EDIT_ROLES):
    if equipment_role(request) not in roles:
        raise PermissionDenied


class EquipmentWriteMixin:
    equipment_roles = EDIT_ROLES

    def dispatch(self, request, *args, **kwargs):
        require_equipment_role(request, self.equipment_roles)
        return super().dispatch(request, *args, **kwargs)
