from rest_framework.permissions import BasePermission


class IsAuthenticatedPatient(BasePermission):
    message = "Authentication required."

    def has_permission(self, request, view):
        return request.user is not None and getattr(request.user, "is_authenticated", False)


class IsVerifiedPatient(IsAuthenticatedPatient):
    """Unverified Firebase accounts may not touch any protected feature."""

    message = "Email address not verified. Verify your email to use this feature."

    def has_permission(self, request, view):
        return super().has_permission(request, view) and request.user.email_verified
