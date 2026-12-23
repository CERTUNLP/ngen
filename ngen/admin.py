from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from taggit.models import (
    Tag as TagOriginal,
)  #  Import the original Tag model from taggit

from ngen.models import *
from ngen.serializers.auth import UserSerializer


class NetworkAdmin(admin.ModelAdmin):
    readonly_fields = ["parent"]


class NgenUserAdmin(UserAdmin):
    """
    The admin site follows the rule of the api: nobody grants what they do
    not hold. A staff member who is not a superuser neither touches a
    superuser nor a user who holds something they do not (changing them
    includes setting their password, which would hand the account over), nor
    edits the flags, groups and permissions of anybody.
    """

    PRIVILEGES = ("is_superuser", "is_staff", "groups", "user_permissions")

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
