from rest_framework.permissions import SAFE_METHODS, IsAuthenticatedOrReadOnly


class IsPostAuthorOrReadOnly(IsAuthenticatedOrReadOnly):
    def has_object_permission(self, request, view, obj):
        return request.method in SAFE_METHODS or obj.user_id == request.user.pk
