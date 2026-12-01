from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.reverse import reverse
from rest_framework.validators import UniqueValidator
from rest_framework_simplejwt.exceptions import (
    AuthenticationFailed,
    InvalidToken,
    TokenError,
)
from rest_framework_simplejwt.serializers import (
    TokenObtainPairSerializer,
    TokenRefreshSerializer,
)
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)
from rest_framework_simplejwt.tokens import RefreshToken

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


def current_session(request):
    """
    The jti of the refresh token of the session that made the request: the
    ``sid`` claim of its access token, or the refresh cookie when the
    request came to a token endpoint. None when it cannot be told.
    """
    if request is None:
        return None
    auth = getattr(request, "auth", None)
    sid = auth.get(SessionRefreshToken.SESSION_CLAIM) if hasattr(auth, "get") else None
    if sid:
        return sid
    cookie = request.COOKIES.get("refresh_token")
    if cookie:
        try:
            return RefreshToken(cookie)["jti"]
        except TokenError:
            pass
    return None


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
        make one, only a staff member makes another one, and groups and
        permissions can only be added by someone who holds them.
        """
        attrs = super().validate(attrs)
        request = self.context.get("request")
        actor = getattr(request, "user", None)
        if actor is not None and actor.is_superuser:
            return attrs

        if self.instance is not None and self.instance.is_superuser:
            raise PermissionDenied("Only a superuser can edit a superuser.")

        errors = {}
        is_staff = getattr(actor, "is_staff", False)
        for flag, allowed in (("is_superuser", False), ("is_staff", is_staff)):
            already = self.instance is not None and getattr(self.instance, flag)
            if attrs.get(flag) and not already and not allowed:
                errors[flag] = "You cannot grant what you do not hold."

        if "groups" in attrs:
            current = set(self.instance.groups.all()) if self.instance else set()
            held = set(actor.groups.all()) if actor is not None else set()
            added = set(attrs["groups"]) - current
            if not added <= held:
                errors["groups"] = "You can only add groups you belong to."

        if "user_permissions" in attrs:
            current = (
                set(self.instance.user_permissions.all()) if self.instance else set()
            )
            held = actor.get_all_permissions() if actor is not None else set()
            added = set(attrs["user_permissions"]) - current
            if not permission_names(added) <= held:
                errors["user_permissions"] = "You can only add permissions you hold."

        # A credential of somebody else hands their account over: it is only
        # set for someone who holds nothing the actor does not
        credentials = [f for f in ("password", "api_key") if f in attrs]
        if credentials and self.instance is not None and self.instance != actor:
            if not self.within_reach(self.instance, actor):
                for field in credentials:
                    errors[field] = (
                        "You cannot set the credentials of a user with "
                        "privileges you do not hold."
                    )

        if errors:
            raise ValidationError(errors)
        return attrs

    @staticmethod
    def within_reach(user, actor):
        """
        Whether the actor holds everything the user holds: the staff flag,
        the groups and the permissions of their own.
        """
        if actor is None:
            return False
        if user.is_staff and not actor.is_staff:
            return False
        if not set(user.groups.all()) <= set(actor.groups.all()):
            return False
        return permission_names(user.user_permissions.all()) <= set(
            actor.get_all_permissions()
        )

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
        if self.initial_data["new_password1"] != value:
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
    The renewal of simplejwt, with the access token minted after the
    rotation of the refresh token: that way it names, in its sid claim, the
    session that is live from now on and not the one that was just rotated.
    """

    token_class = SessionRefreshToken

    def validate(self, attrs):
        refresh = self.token_class(attrs["refresh"])

        user_id = refresh.payload.get(api_settings.USER_ID_CLAIM, None)
        if user_id and (
            user := User.objects.get(**{api_settings.USER_ID_FIELD: user_id})
        ):
            if not api_settings.USER_AUTHENTICATION_RULE(user):
                raise AuthenticationFailed(
                    self.error_messages["no_active_account"], "no_active_account"
                )

        if api_settings.ROTATE_REFRESH_TOKENS:
            if api_settings.BLACKLIST_AFTER_ROTATION:
                refresh.blacklist()
            refresh.set_jti()
            refresh.set_exp()
            refresh.set_iat()
            refresh.outstand()

        data = {"access": str(refresh.access_token)}
        if api_settings.ROTATE_REFRESH_TOKENS:
            data["refresh"] = str(refresh)
        return data


class CookieTokenRefreshSerializer(SessionTokenRefreshSerializer):
    refresh = None

    def validate(self, attrs):
        attrs["refresh"] = self.context["request"].COOKIES.get("refresh_token")
        if attrs["refresh"]:
            return super().validate(attrs)
        else:
            raise InvalidToken("No valid token found in cookie 'refresh_token'")
