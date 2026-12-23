"""
The admin site of the application.
"""

from django.contrib import admin
from django.contrib.admin.forms import AdminPasswordChangeForm
from django.contrib.auth.views import PasswordChangeView
from django.urls import reverse


class SessionClosingOwnPasswordChangeForm(AdminPasswordChangeForm):
    """
    Changing the own password on the admin site ends the sessions opened
    with the old one, as the api and the password page of a user do.
    """

    def save(self, commit=True):
        from ngen.serializers.auth import revoke_tokens

        user = super().save(commit=commit)
        if commit:
            revoke_tokens(user)
        return user


class NgenAdminSite(admin.AdminSite):
    def password_change(self, request, extra_context=None):
        # the one of django, which fixes its form, with the form above
        url = reverse("admin:password_change_done", current_app=self.name)
        defaults = {
            "form_class": SessionClosingOwnPasswordChangeForm,
            "success_url": url,
            "extra_context": {**self.each_context(request), **(extra_context or {})},
        }
        if self.password_change_template is not None:
            defaults["template_name"] = self.password_change_template
        request.current_app = self.name
        return PasswordChangeView.as_view(**defaults)(request)
