from django import forms
from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin, UserAdmin
from django.contrib.auth.forms import AdminPasswordChangeForm
from django.contrib.auth.models import Group
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)
from taggit.models import (
    Tag as TagOriginal,
)  #  Import the original Tag model from taggit

from ngen.models import *
from ngen.serializers.auth import (
    UserSerializer,
    holds_all,
    revoke_tokens,
    users_within_reach,
)

# The admins these packages register, loaded here so that they are there to
# be replaced below whatever the order of the applications
from django_celery_beat import admin as celery_beat_admin  # noqa: F401, E402
from rest_framework.authtoken import admin as authtoken_admin  # noqa: F401, E402
from rest_framework_simplejwt.token_blacklist import (  # noqa: F401, E402
    admin as token_blacklist_admin,
)


class NetworkAdmin(admin.ModelAdmin):
    readonly_fields = ["parent"]


class SessionClosingPasswordChangeForm(AdminPasswordChangeForm):
    """
    A password set on the admin site ends the sessions opened with the old
    one, as the api does.
    """

    def save(self, commit=True):
        user = super().save(commit=commit)
        if commit:
            revoke_tokens(user)
        return user


class NgenUserAdmin(UserAdmin):
    """
    The admin site follows the rule of the api: nobody grants what they do
    not hold. A staff member who is not a superuser neither touches a
    superuser nor a user who holds something they do not (changing them
    includes setting their password, which would hand the account over), nor
    edits the flags, groups and permissions of anybody.
    """

    PRIVILEGES = ("is_superuser", "is_staff", "groups", "user_permissions")
    change_password_form = SessionClosingPasswordChangeForm

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        # a closed account does not keep its sessions, as with the api
        if change and not obj.is_active:
            revoke_tokens(obj)

    @staticmethod
    def beyond_reach(request, obj):
        actor = request.user
        if obj is None or actor.is_superuser:
            return False
        return obj.is_superuser or not UserSerializer.within_reach(obj, actor)

    def has_change_permission(self, request, obj=None):
        # the password page asks this same question before it sets one
        if self.beyond_reach(request, obj):
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        # asked user by user by the "delete selected" action as well
        if self.beyond_reach(request, obj):
            return False
        return super().has_delete_permission(request, obj)

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if not request.user.is_superuser:
            fields += [f for f in self.PRIVILEGES if f not in fields]
        return fields


class NgenGroupAdmin(GroupAdmin):
    """
    The rule of the api for groups: a staff member who is not a superuser
    only adds to a group the permissions they hold, or they would add to
    their own group whatever they lack, and neither changes nor deletes a
    group that has a permission they do not hold.
    """

    @staticmethod
    def beyond_reach(request, obj):
        # a group with a permission the actor lacks is not theirs to empty
        # or delete: its members would be left within their reach
        actor = request.user
        if obj is None or actor.is_superuser:
            return False
        return not holds_all(actor, obj.permissions.all())

    def has_change_permission(self, request, obj=None):
        if self.beyond_reach(request, obj):
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if self.beyond_reach(request, obj):
            return False
        return super().has_delete_permission(request, obj)

    def get_form(self, request, obj=None, change=False, **kwargs):
        form = super().get_form(request, obj, change=change, **kwargs)
        actor = request.user
        if actor.is_superuser:
            return form

        class HeldPermissionsForm(form):
            def clean_permissions(self):
                permissions = self.cleaned_data["permissions"]
                current = (
                    set(self.instance.permissions.all()) if self.instance.pk else set()
                )
                if not holds_all(actor, set(permissions) - current):
                    raise forms.ValidationError(
                        "You can only add permissions you hold."
                    )
                return permissions

        return HeldPermissionsForm


class SuperuserOnlyAdmin:
    """
    For the periodic tasks the task package registers on the admin site: one
    of them runs any task of the application with any argument, which no
    group should reach through a model permission.
    """

    def has_module_permission(self, request):
        return request.user.is_superuser and super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser and super().has_view_permission(request, obj)

    def has_add_permission(self, request):
        return request.user.is_superuser and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser and super().has_delete_permission(request, obj)


class TokensWithinReachAdmin:
    """
    For the api tokens and the refresh tokens the token packages register on
    the admin site. They are shown in full and either is good to sign in as
    its user, so the permissions on them, which the administrators hold to
    act on the tokens of the users, follow the rule of the users: whoever is
    not a superuser and manages users (change_user) sees and acts on the
    tokens of the users within their reach, their own among them, and on no
    others; whoever does not manage users, on their own only.
    """

    def owners(self, request):
        # the tokens of the others are for whoever manages users, as their
        # passwords are; anybody else has their own
        if request.user.has_perm("ngen.change_user"):
            return users_within_reach(request.user)
        return User.objects.filter(pk=request.user.pk)

    def get_queryset(self, request):
        tokens = super().get_queryset(request)
        if request.user.is_superuser:
            return tokens
        owner = "token__user" if self.model is BlacklistedToken else "user"
        return tokens.filter(**{f"{owner}__in": self.owners(request)})

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        # what a token is made for, moved to or blacklisted of
        if not request.user.is_superuser:
            if db_field.name == "user":
                kwargs["queryset"] = self.owners(request)
            elif db_field.name == "token":
                kwargs["queryset"] = OutstandingToken.objects.filter(
                    user__in=self.owners(request)
                )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


REPLACED_ADMINS = {
    "authtoken": TokensWithinReachAdmin,
    "token_blacklist": TokensWithinReachAdmin,
    "django_celery_beat": SuperuserOnlyAdmin,
}

for model, registered in list(admin.site._registry.items()):
    rule = REPLACED_ADMINS.get(model._meta.app_label)
    if rule is not None:
        admin.site.unregister(model)
        admin.site.register(
            model,
            type(
                f"{rule.__name__[:-5]}{type(registered).__name__}",
                (rule, type(registered)),
                {},
            ),
        )


class EventAdmin(admin.ModelAdmin):
    readonly_fields = ["parent"]

    def save_model(self, request, obj, form, change):
        if not obj.reporter:
            obj.reporter = request.user
        super().save_model(request, obj, form, change)


# administration
admin.site.register(Feed)
admin.site.register(Priority)
admin.site.register(Tlp)
admin.site.register(User, NgenUserAdmin)
admin.site.unregister(Group)
admin.site.register(Group, NgenGroupAdmin)

# announcement
admin.site.register(Announcement)

# artifact
admin.site.register(Artifact)
admin.site.register(ArtifactRelation)
admin.site.register(ArtifactEnrichment)

# case
admin.site.register(Case)
admin.site.register(Event, EventAdmin)
admin.site.register(Evidence)
admin.site.register(CaseTemplate)

# constituency
admin.site.register(Network, NetworkAdmin)
admin.site.register(Contact)
admin.site.register(NetworkEntity)

# message
admin.site.register(Message)

# state
admin.site.register(State)
admin.site.register(Edge)

# taxonomy
admin.site.register(TaxonomyGroup)
admin.site.register(Taxonomy)
admin.site.register(Report)
admin.site.register(Playbook)
admin.site.register(Task)
admin.site.register(TodoTask)

# communication
admin.site.register(CommunicationChannel)
admin.site.register(CommunicationType)
admin.site.register(CommunicationChannelTypeRelation)

# tag
admin.site.unregister(TagOriginal)  # Unregister original Tag model
admin.site.register(Tag)

# analysis
admin.site.register(EventAnalysis)

# mapping
admin.site.register(AnalyzerMapping)
admin.site.register(EmailMessage)
