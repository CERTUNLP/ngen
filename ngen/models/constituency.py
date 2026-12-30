import uuid
from datetime import timedelta
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy
from model_utils import Choices
from constance import config

from ngen.models import Event
from ngen.tasks import send_contact_check_reminder, send_contact_check_submitted
from ngen.models.common.mixins import (
    AuditModelMixin,
    PriorityModelMixin,
    AddressModelMixin,
    TreeModelMixin,
    SlugModelMixin,
    ValidationModelMixin,
    AddressManager,
)


class NetworkManager(AddressManager):
    def default_network(self, network):
        """
        Return the default network for the given network type, based on the field_name and default value of the network.
        """
        return self.filter(**{network.field_name(): network.default()})

    def children_of(self, network: "Network"):
        """
        Return all networks that are children of the given network. Not necessarily already assigned to the network.
        """
        children = None
        if network.cidr:
            children = self.filter(cidr__net_contained=str(network.cidr))
        elif network.domain != None:
            children = self.filter(domain__endswith=network.domain).exclude(
                domain=network.domain
            )
        return children

    def direct_children_of(self, network: "Network"):
        """
        Return all networks that are children of the given network.
        Not necessarily already assigned to the network.
        But only the direct children, not the children of the children.
        """
        children = None
        if network.cidr:
            children = self.filter(cidr__net_contained=str(network.cidr))
        elif network.domain != None:
            children = self.filter(domain__endswith=network.domain).exclude(
                domain=network.domain
            )

        parent = network.parent if network.parent else self.parent_of(network).first()

        if children and parent:
            children = children.filter(parent=parent)

        return children

    def default_ipv4(self):
        return self.defaults_ipv4()[:1]

    def default_ipv6(self):
        return self.defaults_ipv6()[:1]

    def default_domain(self):
        return self.defaults_domain()[:1]


class Network(AuditModelMixin, TreeModelMixin, AddressModelMixin, ValidationModelMixin):
    contacts = models.ManyToManyField(
        "ngen.Contact", blank=True, related_name="networks"
    )
    active = models.BooleanField(default=True)
    TYPE = Choices(
        ("internal", gettext_lazy("Internal")), ("external", gettext_lazy("External"))
    )
    type = models.CharField(choices=TYPE, default=TYPE.internal, max_length=20)
    network_entity = models.ForeignKey(
        "ngen.NetworkEntity",
        models.SET_NULL,
        null=True,
        blank=True,
        related_name="networks",
    )
    objects = NetworkManager()
    node_order_by = ["parent", "-cidr", "domain"]

    class Meta:
        db_table = "network"
        ordering = ["-cidr"]
        permissions = [
            ("view_network_network_admin", "Can view network as network admin"),
            ("add_network_network_admin", "Can add network as network admin"),
            ("change_network_network_admin", "Can change network as network admin"),
            ("delete_network_network_admin", "Can delete network as network admin"),
        ]

    @classmethod
    def find_problems(cls):
        pass

    @classmethod
    def fix_tree(cls):
        for network in (
            Network.objects.exclude(cidr__endswith="32")
            .exclude(cidr="0.0.0.0/0")
            .order_by("cidr")
        ):
            network.save()

    def delete(self):
        # Update the parent Network of the children
        if self.get_children():
            self.get_children().update(parent=self.parent)
        # Update the network of the events
        self.events.update(network=self.parent)
        super().delete()

    def clean(self):
        """Ensure that the parent of the network is the correct one,
        this should be called at the end of clean, before
        doing save and after assign _state.adding at full_clean"""
        super().clean()
        if not self._state.adding:
            # Is not new. Needed by django admin because it validates with None object
            self.get_children().update(parent=self.parent)
        self.parent = Network.objects.parent_of(self).exclude(pk=self.pk).first()

    def validate_unique(self, exclude=None):
        super().validate_unique(exclude)
        if self.address:
            fn = self.field_name()
            qs = self.__class__.objects.filter(**{fn: self.address}).exclude(pk=self.pk)
            if qs.exists():
                raise ValidationError(
                    {
                        f"{fn}": [
                            f"Already exists an object of {self._meta.model_name} with this {fn}"
                        ]
                    }
                )
        else:
            raise ValidationError(
                {"__all__": [f"Network must have a valid address (cidr/domain)"]}
            )

    def _reorder_events_of_my_parent_and_me(self):
        if self.parent:
            # Events that truly belong to me
            my_events = self.parent.events.children_of(self)

            # Events that should remain with the parent
            parent_events = self.events.exclude(pk__in=my_events)

            # Bulk update
            parent_events.update(network=self.parent)
            my_events.update(network=self)
        else:
            Event.objects.children_of(self).filter(network=None).update(network=self)

    def _reorder_networks_that_belongs_to_me(self):
        Network.objects.direct_children_of(self).update(parent=self)

    def save(self, *args, **kwargs):
        self.full_clean()

        # Check if the network is being updated
        network_changed = False
        old_parent = None
        if self.pk:
            # if the network is being updated
            # Take old parent reference (if it existed in the DB)
            old = Network.objects.filter(pk=self.pk).first()
            if old:
                network_changed = old.cidr != self.cidr or old.domain != self.domain
                if network_changed:
                    old_parent = old.parent

        super().save(*args, **kwargs)

        # Order networks and events on edit network
        if network_changed:
            # Order old events
            if old_parent and old_parent.pk != self.parent_id:
                # If I changed parents, return the events to the old parent
                old_events = Event.objects.filter(network=self)
                old_events.update(network=old_parent)

        # Order networks
        self._reorder_networks_that_belongs_to_me()

        # Order events
        self._reorder_events_of_my_parent_and_me()

    def ancestors_email_contacts(self, priority):
        return self.get_ancestors_related(
            lambda obj: obj.contacts.filter(type="email").filter(
                priority__severity__gte=priority
            )
        )

    def email_contacts(self, priority):
        return self.contacts.filter(type="email").filter(
            priority__severity__gte=priority
        )


class Contact(AuditModelMixin, PriorityModelMixin, ValidationModelMixin):
    name = models.CharField(max_length=255)
    username = models.CharField(max_length=255, unique=True)
    public_key = models.CharField(max_length=4000, null=True, blank=True)
    TYPE = Choices(
        ("email", gettext_lazy("Email")),
        ("telegram", gettext_lazy("Telegram")),
        ("phone", gettext_lazy("Phone")),
        ("uri", gettext_lazy("URI")),
    )
    type = models.CharField(choices=TYPE, default=TYPE.email, max_length=20)
    ROLE = Choices(
        ("technical", gettext_lazy("Technical")),
        ("administrative", gettext_lazy("Administrative")),
        ("abuse", gettext_lazy("Abuse")),
        ("notifications", gettext_lazy("Notifications")),
        ("noc", gettext_lazy("NOC")),
    )
    role = models.CharField(choices=ROLE, default=ROLE.administrative, max_length=20)
    users = models.ManyToManyField(
        "ngen.User",
        blank=True,
        related_name="contacts",
    )
    last_check = models.OneToOneField(
        "ContactCheck",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="last_for_contact",
    )

    def __init__(self, *args, **kwargs):
        super(Contact, self).__init__(*args, **kwargs)

    def __str__(self):
        return "%s (%s)" % (self.username, self.role)

    def clean(self):
        """
        An email contact is loaded only with an address that django's own
        validator takes: the one the lookup by email applies to what it is
        asked, and the one the form of the frontend mirrors. It is checked
        when the contact is new or when its address or its type change, so a
        contact that was loaded before with something else can still be saved
        for another reason until it is corrected.
        """
        super().clean()
        if self.type != self.TYPE.email or not self.username:
            return
        try:
            validate_email(self.username)
        except ValidationError as error:
            if self.pk and (
                Contact.objects.filter(
                    pk=self.pk, username=self.username, type=self.type
                ).exists()
            ):
                return
            raise ValidationError({"username": error})

    class Meta:
        db_table = "contact"
        ordering = ["username"]
        permissions = [
            ("view_contact_network_admin", "Can view contact as network admin"),
            ("add_contact_network_admin", "Can add contact as network admin"),
            ("change_contact_network_admin", "Can change contact as network admin"),
            ("delete_contact_network_admin", "Can delete contact as network admin"),
            (
                "view_contact_networks",
                "Can look up a contact and its active networks by email",
            ),
        ]


class NetworkEntity(AuditModelMixin, SlugModelMixin, ValidationModelMixin):
    name = models.CharField(max_length=255)
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.name

    class Meta:
        db_table = "network_entity"
        permissions = [
            (
                "view_networkentity_network_admin",
                "Can view network entity as network admin",
            ),
            (
                "add_networkentity_network_admin",
                "Can add network entity as network admin",
            ),
            (
                "change_networkentity_network_admin",
                "Can change network entity as network admin",
            ),
            (
                "delete_networkentity_network_admin",
                "Can delete network entity as network admin",
            ),
        ]


class ContactCheck(AuditModelMixin):
    contact = models.ForeignKey(
        "Contact",
        on_delete=models.CASCADE,
        related_name="checks",
    )
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    accessed_at = models.DateTimeField(null=True, blank=True)
    confirmed = models.BooleanField(
        null=True,
        blank=True,
        help_text="If the contact confirmed that their information is up-to-date.",
    )
    is_lastone = models.BooleanField(
        default=True,
        help_text="If the ContactCheck is the last one.",
    )
    notes = models.TextField(blank=True, null=True)

    class Meta:
        db_table = "contact_check"
        verbose_name = "Contact Verification"
        verbose_name_plural = "Contact Verifications"

    def __str__(self):
        return f"Check {self.uuid} for {self.contact.username}"

    @property
    def is_pending(self):
        return self.accessed_at is None

    @property
    def is_valid(self):
        return self.is_pending is True and self.is_lastone is True and not self.is_old()

    def is_old(self):
        if self.created:
            seconds = config.CONTACT_CHECK_MAX_TIME
            if seconds:
                return self.created + timedelta(seconds=seconds) < timezone.now()
        return False

    def save(self, *args, **kwargs):
        is_new = self._state.adding
        if is_new:
            # If new, check if the frontend public URL is configured
            if not config.FRONTEND_PUBLIC_URL:
                raise ValidationError(
                    {
                        "__all__": "Frontend public URL must be configured to create a contact check."
                    }
                )
        else:
            # If not new, check if the link has already been used
            old = ContactCheck.objects.filter(pk=self.pk).first()
            if old:
                if not old.is_pending:
                    raise ValidationError(
                        {
                            "__all__": "This link has already been used or is no longer valid."
                        }
                    )

        # Disable old checks for the contact
        if is_new:
            ContactCheck.objects.filter(contact=self.contact).exclude(
                pk=self.pk
            ).exclude(is_lastone=False).update(is_lastone=False)

        # Save the contact check
        super().save(*args, **kwargs)

        if is_new:
            # If new, set the last check for the contact instance
            Contact.objects.filter(id=self.contact_id).update(last_check=self)
            send_contact_check_reminder.delay(self.pk)
        else:
            if not self.confirmed and not self.is_pending and old and old.is_pending:
                # If not new, check if the data of the contact is not confirmed
                # and send a notification
                send_contact_check_submitted.delay(self.pk)

    def get_validation_url(self):
        frontend_url = config.FRONTEND_PUBLIC_URL
        if frontend_url.endswith("/"):
            frontend_url = frontend_url[:-1]
        path = f"/contactcheck/validate/{self.uuid}"
        return f"{frontend_url}{path}"

    def get_autoconfirm_url(self):
        return f"{self.get_validation_url()}?confirm=true"
