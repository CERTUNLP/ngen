from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.reverse import reverse
from rest_framework.validators import UniqueValidator
from rest_framework_simplejwt.exceptions import InvalidToken
from rest_framework_simplejwt.serializers import (
    TokenObtainPairSerializer,
    TokenRefreshSerializer,
)
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)

from ngen.models import User
from ngen.tokens import SessionRefreshToken
from .common.mixins import AuditSerializerMixin


def permission_names(permissions):
    """
    The "app_label.codename" names of the given Permission objects.
    """
    return {
        f"{app_label}.{codename}"
        for app_label, codename in Permission.objects.filter(
            pk__in=[permission.pk for permission in permissions]
        ).values_list("content_type__app_label", "codename")
    }


def effective_permissions(user):
    """
    The names of the permissions the user holds, on their own and through
    their groups. Read from the database and not from the backends, which
    answer with none for an account that is not active: such an account
    holds what it will have again the day it is opened.
    """
    return {
        f"{app_label}.{codename}"
        for app_label, codename in Permission.objects.filter(
            Q(user=user) | Q(group__user=user)
        ).values_list("content_type__app_label", "codename")
    }


def users_within_reach(actor):
    """
    The users the actor holds everything of, as a queryset: the ones
    UserSerializer.within_reach answers for one by one. Nobody is beyond a
    superuser; for anyone else a superuser is, and so is a staff member for
    whoever is not one, and whoever has, on their own or through a group, a
    permission the actor lacks.
    """
    users = User.objects.all()
    if actor.is_superuser:
        return users
    # a closed account holds nothing while it is closed, as the backends say
    held = (
        Permission.objects.filter(Q(user=actor) | Q(group__user=actor))
        if actor.is_active
        else Permission.objects.none()
    )
    lacked = Permission.objects.exclude(pk__in=held.values("pk"))
    beyond = (
        Q(is_superuser=True)
        | Q(user_permissions__in=lacked)
        | Q(groups__permissions__in=lacked)
    )
    if not actor.is_staff:
        beyond |= Q(is_staff=True)
    return users.exclude(pk__in=User.objects.filter(beyond).values("pk"))


def holds_all(actor, permissions):
    """
    Whether the actor holds every one of the given Permission objects, on
    their own or through a group.
    """
    if actor is None:
        return not permissions
    return permission_names(permissions) <= set(actor.get_all_permissions())


def current_session(request):
    """
    The jti of the refresh token of the session that made the request: the
    ``sid`` claim of its access token. None when it cannot be told, as with
    an access token minted before the claim existed, or with a request that
    did not come with one (the refresh cookie never reaches these endpoints,
    it is scoped to the token endpoint).
    """
    if request is None:
        return None
    auth = getattr(request, "auth", None)
    sid = auth.get(SessionRefreshToken.SESSION_CLAIM) if hasattr(auth, "get") else None
    return sid or None


def revoke_tokens(user, request=None):
    """
    Take every live refresh token of the user out of circulation, so that a
    session does not outlive the password it was opened with. The session of
    the request itself is kept: whoever is changing the password is the one
    holding it.
    """
    tokens = OutstandingToken.objects.filter(
        user=user, expires_at__gt=timezone.now(), blacklistedtoken__isnull=True
    )
    current = current_session(request)
    if current:
        tokens = tokens.exclude(jti=current)
    for token in tokens:
        BlacklistedToken.objects.get_or_create(token=token)


def password_validation(password):
    if (
        len(password) < 8
        or password.isdigit()
        or password.isalpha()
        or password.islower()
        or password.isupper()
        or password.isalnum()
    ):
        raise serializers.ValidationError(
            "Password must be at least 8 characters long, contain at least one letter, contain at least one number, contain at least one uppercase letter, contain at least one lowercase letter, contain at least one special character"
        )
    return password


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(max_length=128, write_only=True)
    username = serializers.CharField(max_length=255, required=True)
    email = serializers.EmailField(required=True)

    class Meta:
        model = User
        fields = ["id", "username", "password", "email", "is_active"]

    def validate_password(self, value):
        # The same policy the users page asks for: signing up was a way around it
        return password_validation(value)

    def create(self, validated_data):
        # Without the case, which is how the login and the sso link read it
        if User.objects.filter(email__iexact=validated_data["email"]).exists():
            raise ValidationError({"success": False, "msg": "Email already taken"})

        return User.objects.create_user(**validated_data)


class UserSerializer(serializers.HyperlinkedModelSerializer):
    history = serializers.SerializerMethodField()
    password = serializers.CharField(write_only=True, required=False)
    # The unique validator the model gives is written as an exact match, and
    # the email is stored without its case, so it would let a duplicate in
    email = serializers.EmailField(
        required=True,
        validators=[
            UniqueValidator(
                queryset=User.objects.all(),
                lookup="iexact",
                message="user with this email address already exists.",
            )
        ],
    )
    contacts = serializers.HyperlinkedRelatedField(
        many=True,
        read_only=True,
        view_name="contact-detail",
    )

    class Meta:
        model = User
        fields = [
            "url",
            "history",
            "last_login",
            "is_superuser",
            "username",
            "first_name",
            "last_name",
            "email",
            "password",
            "is_staff",
            "is_network_admin",
            "contacts",
            "is_active",
            "date_joined",
            "created",
            "modified",
            "api_key",
            "priority",
            "groups",
            "user_permissions",
        ]
        # A credential: set through the api, never read back from it
        extra_kwargs = {"api_key": {"write_only": True}}

    def get_history(self, obj):
        return reverse(
            "user-logentry-list",
            kwargs={"pk": obj.id},
            request=self.context.get("request"),
        )

    def to_representation(self, obj):
        rep = super().to_representation(obj)
        if "password" in rep:
            if rep.get("password"):
                rep["password"] = "********"
            else:
                rep["password"] = None
        return rep

    def validate(self, attrs):
        """
        Nobody hands out what they do not hold. A superuser may do anything;
        anyone else who administers users cannot touch a superuser account nor
        make one, only a staff member makes another one, and a permission
        can only be added by someone who holds it, a group by someone who
        holds every permission it gives. Nor is a user who holds something
        the actor does not edited at all: taking it away and then setting
        their password would hand the account over. What counts is what is
        held, not through which group: an administrator manages an analyst
        without belonging to the group of the analysts.
        """
        attrs = super().validate(attrs)
        request = self.context.get("request")
        actor = getattr(request, "user", None)
        if actor is not None and actor.is_superuser:
            return attrs

        if self.instance is not None and self.instance.is_superuser:
            raise PermissionDenied("Only a superuser can edit a superuser.")
        if (
            self.instance is not None
            and self.instance != actor
            and not self.within_reach(self.instance, actor)
        ):
            raise PermissionDenied(
                "You cannot edit a user with privileges you do not hold."
            )

        errors = {}
        is_staff = getattr(actor, "is_staff", False)
        for flag, allowed in (("is_superuser", False), ("is_staff", is_staff)):
            already = self.instance is not None and getattr(self.instance, flag)
            if attrs.get(flag) and not already and not allowed:
                errors[flag] = "You cannot grant what you do not hold."

        if "groups" in attrs:
            current = set(self.instance.groups.all()) if self.instance else set()
            added = set(attrs["groups"]) - current
            given = Permission.objects.filter(group__in=added)
            if added and not holds_all(actor, given):
                errors["groups"] = "You can only add groups whose permissions you hold."

        if "user_permissions" in attrs:
            current = (
                set(self.instance.user_permissions.all()) if self.instance else set()
            )
            added = set(attrs["user_permissions"]) - current
            if not holds_all(actor, added):
                errors["user_permissions"] = "You can only add permissions you hold."

        if errors:
            raise ValidationError(errors)
        return attrs

    @staticmethod
    def within_reach(user, actor):
        """
        Whether the actor holds everything the user holds: the superuser
        and staff flags, and every permission the user has, on their own or
        through a group.
        """
        if actor is None:
            return False
        if actor.is_superuser:
            return True
        if user.is_superuser:
            return False
        if user.is_staff and not actor.is_staff:
            return False
        return effective_permissions(user) <= set(actor.get_all_permissions())

    def create(self, validated_data):
        groups_data = validated_data.pop("groups", None)
        permissions_data = validated_data.pop("user_permissions", None)
        password = validated_data.pop("password", None)

        instance = self.Meta.model(**validated_data)

        if password:
            password_validation(password)
            instance.set_password(password)

        instance.save()

        if permissions_data is not None:
            instance.user_permissions.set(permissions_data)

        if groups_data is not None:
            instance.groups.set(groups_data)

        return instance

    def update(self, instance, validated_data):
        groups_data = validated_data.pop("groups", None)
        permissions_data = validated_data.pop("user_permissions", None)

        password = validated_data.pop("password", None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        if password:
            password_validation(password)
            instance.set_password(password)

        # Update permissions
        if permissions_data is not None:
            instance.user_permissions.set(permissions_data)

        # Update groups
        if groups_data is not None:
            instance.groups.set(groups_data)

        instance.save()

        # A new password or a closed account ends the sessions that are open
        if password or not instance.is_active:
            revoke_tokens(instance, self.context.get("request"))
        return instance


class UserProfileSerializer(AuditSerializerMixin):
    old_password = serializers.CharField(
        max_length=128, write_only=True, required=False
    )
    new_password1 = serializers.CharField(
        max_length=128, write_only=True, required=False
    )
    new_password2 = serializers.CharField(
        max_length=128, write_only=True, required=False
    )

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "email",
            "first_name",
            "last_name",
            "is_active",
            "is_staff",
            "is_network_admin",
            "is_superuser",
            "date_joined",
            "last_login",
            "priority",
            "groups",
            "user_permissions",
            "old_password",
            "new_password1",
            "new_password2",
        ]
        read_only_fields = [
            "id",
            "username",
            "email",
            "is_active",
            "is_staff",
            "is_network_admin",
            "is_superuser",
            "date_joined",
            "last_login",
            "priority",
            "groups",
            "user_permissions",
        ]
        extra_kwargs = {
            "new_password1": {"write_only": True},
            "new_password2": {"write_only": True},
            "old_password": {"write_only": True},
        }

    def validate_old_password(self, value):
        if not self.instance.check_password(value):
            raise serializers.ValidationError("The password you entered is invalid.")
        return value

    def validate_new_password1(self, value):
        if not "old_password" in self.initial_data:
            raise serializers.ValidationError("Old password field is required.")
        if self.instance.check_password(value):
            raise serializers.ValidationError(
                "The new password must be different from the old one."
            )
        password_validation(value)
        return value

    def validate_new_password2(self, value):
        if self.initial_data.get("new_password1") != value:
            raise serializers.ValidationError("The two password fields didn’t match.")
        return value

    def update(self, instance, validated_data):
        for attr, value in validated_data.items():
            if attr == "new_password1":
                instance.set_password(value)
            else:
                setattr(instance, attr, value)
        instance.save()
        if "new_password1" in validated_data:
            revoke_tokens(instance, self.context.get("request"))
        return instance


class GroupSerializer(AuditSerializerMixin):
    permissions = serializers.HyperlinkedRelatedField(
        queryset=Permission.objects.prefetch_related("content_type").all(),
        many=True,
        view_name="permission-detail",
    )

    class Meta:
        model = Group
        fields = "__all__"

    def validate(self, attrs):
        """
        A group hands its permissions to its members, so the rule of the
        users holds here too: only a superuser adds to a group a permission
        they do not hold. Otherwise whoever edits groups would add to their
        own whatever they lack. The ones the group already has are sent
        back unchanged by the form and pass. Nor is a group that has a
        permission the actor lacks edited at all: emptying it would leave
        its members within the reach of the actor.
        """
        attrs = super().validate(attrs)
        request = self.context.get("request")
        actor = getattr(request, "user", None)
        if actor is not None and actor.is_superuser:
            return attrs
        if self.instance is not None and not holds_all(
            actor, self.instance.permissions.all()
        ):
            raise PermissionDenied(
                "You cannot edit a group with permissions you do not hold."
            )
        if "permissions" in attrs:
            current = set(self.instance.permissions.all()) if self.instance else set()
            if not holds_all(actor, set(attrs["permissions"]) - current):
                raise ValidationError(
                    {"permissions": "You can only add permissions you hold."}
                )
        return attrs


class GroupMinifiedSerializer(AuditSerializerMixin):
    class Meta:
        model = Group
        fields = ["url", "name"]
        read_only_fields = ["url"]


class PermissionSerializer(AuditSerializerMixin):
    content_type = serializers.HyperlinkedRelatedField(
        queryset=ContentType.objects.all().prefetch_related("permission_set"),
        view_name="contenttype-detail",
    )

    class Meta:
        model = Permission
        fields = "__all__"


class UserMinifiedSerializer(AuditSerializerMixin):
    class Meta:
        model = User
        fields = ["url", "username", "email"]


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    token_class = SessionRefreshToken

    def validate(self, attrs):
        data = super().validate(attrs)

        data_user = reverse(
            "user-detail",
            kwargs={"pk": self.user.id},
            request=self.context.get("request"),
        )
        data_priority = reverse(
            "priority-detail",
            kwargs={"pk": self.user.priority.id},
            request=self.context.get("request"),
        )
        # Get all permissions from groups and user
        perms = (
            Permission.objects.filter(group__in=self.user.groups.all())
            | self.user.user_permissions.all()
        )
        perms = {p.codename for p in perms.distinct()}

        data.update(
            {
                "user": {
                    "id": self.user.id,
                    "url": data_user,
                    "email": self.user.email,
                    "first_name": self.user.first_name,
                    "last_name": self.user.last_name,
                    "priority": data_priority,
                    "last_login": self.user.last_login,
                    "date_joined": self.user.date_joined,
                    "is_superuser": self.user.is_superuser,
                    "is_staff": self.user.is_staff,
                    "permissions": perms,
                    "is_network_admin": self.user.is_network_admin,
                }
            }
        )

        return data


class SessionTokenRefreshSerializer(TokenRefreshSerializer):
    """
    The renewal of simplejwt, with the access token minted again after the
    rotation of the refresh token: that way its sid claim names the session
    that is live from now on, not the one that was just rotated.
    """

    token_class = SessionRefreshToken

    def validate(self, attrs):
        data = super().validate(attrs)
        if "refresh" in data:
            data["access"] = str(self.token_class(data["refresh"]).access_token)
        return data


class CookieTokenRefreshSerializer(SessionTokenRefreshSerializer):
    refresh = None

    def validate(self, attrs):
        attrs["refresh"] = self.context["request"].COOKIES.get("refresh_token")
        if attrs["refresh"]:
            return super().validate(attrs)
        else:
            raise InvalidToken("No valid token found in cookie 'refresh_token'")
