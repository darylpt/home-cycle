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

    CONTEXT_FREE_URL_NAMES = {"offline", "service_worker"}

    def process_view(self, request, view_func, view_args, view_kwargs):
        request.has_household = False
        match = request.resolver_match
        if request.path_info.startswith("/static/"):
            return None
        if match is not None and match.url_name in self.CONTEXT_FREE_URL_NAMES:
            return None
        user = getattr(request, "user", None)
        is_authenticated = user is not None and user.is_authenticated
        if is_authenticated:
            request.has_household = Membership.objects.filter(user=user).exists()
        if match is not None and match.url_name in self.ALLOWED_URL_NAMES:
            return None
        if not is_authenticated:
            return None
        if request.has_household:
            return None
        return render(request, "households/no_household.html", status=403)
