from django.shortcuts import render

from .models import Membership


class HouseholdMembershipMiddleware:
    ALLOWED_URL_NAMES = {
        "login",
        "logout",
        "signup",
        "invitation_accept",
        "offline",
        "service_worker",
    }

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        if match is not None and match.url_name in self.ALLOWED_URL_NAMES:
            return None
        if request.path_info.startswith("/static/"):
            return None
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        if Membership.objects.filter(user=user).exists():
            return None
        return render(request, "households/no_household.html", status=403)
