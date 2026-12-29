import logging
import os
import shutil

from PIL import Image
from constance import config
from constance.signals import config_updated
from django.conf import settings
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_save
from django.dispatch import receiver
from django_celery_beat.models import PeriodicTask
from django.core.cache import cache
from rest_framework.authtoken.models import Token

from ngen.models import ArtifactRelation

import json

logger = logging.getLogger(__name__)


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_auth_token(sender, instance=None, created=False, **kwargs):
    if created:
        Token.objects.create(user=instance)


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def auto_link_contact_by_email(sender, instance=None, created=False, **kwargs):
    from ngen.models.constituency import Contact

    if not created or not config.AUTO_LINK_CONTACT_BY_EMAIL:
        return

    contacts = Contact.objects.filter(
        username=instance.email, type=Contact.TYPE.email
    )
    for contact in contacts:
        contact.users.add(instance)


@receiver(config_updated)
def config_updated_handler(sender, key, old_value, new_value, **kwargs):
    """
    Callback function for Constance config update
    """
    if new_value is not None:
        cache.set(f"constance:{key}", new_value)

    if (
        key == "TEAM_LOGO"
        and new_value
        and new_value != settings.CONSTANCE_CONFIG["TEAM_LOGO"][0]
    ):
        # The value is a setting anybody with change_constance writes: only a
        # file inside the logo directory is taken, anything else is ignored
        logo_dir = os.path.realpath(os.path.dirname(settings.LOGO_PATH))
        new_file = os.path.realpath(os.path.join(settings.MEDIA_ROOT, new_value))
        default = settings.CONSTANCE_CONFIG["TEAM_LOGO"][0]
        if os.path.commonpath([logo_dir, new_file]) != logo_dir:
            logger.warning("TEAM_LOGO outside of the logo directory ignored: %r", new_value)
            config.TEAM_LOGO = default
            return
        if not os.path.isfile(new_file):
            logger.warning("TEAM_LOGO is not a file, ignored: %r", new_value)
            config.TEAM_LOGO = default
            return
        # The upload view only takes an image, but the setting may name any
        # file of the directory: it is decoded whole and the thumbnail made
        # before anything is copied or removed, so a file that is not an
        # image of an accepted format and size is left where it is
        try:
            with Image.open(new_file) as image:
                if image.format not in settings.LOGO_FORMATS:
                    raise ValueError(f"format {image.format}")
                width, height = image.size
                if width * height > settings.LOGO_MAX_PIXELS:
                    raise ValueError("too many pixels")
                image.load()
                # the thumbnail is a png, which a cmyk jpeg cannot be saved as
                wide = image.convert("RGBA")
                wide.thumbnail(settings.LOGO_WIDE_SIZE)
        except Exception:
            logger.warning("TEAM_LOGO is not an image, ignored: %r", new_value)
            config.TEAM_LOGO = default
            return

        if new_file != os.path.realpath(settings.LOGO_PATH):
            shutil.copy(new_file, settings.LOGO_PATH)
            os.remove(new_file)
        wide.save(settings.LOGO_WIDE_PATH)

        config.TEAM_LOGO = default

    elif (
        key in ["EMAIL_HOST", "EMAIL_PORT", "EMAIL_USERNAME", "EMAIL_PASSWORD"]
        and new_value
    ):
        try:
            task = PeriodicTask.objects.filter(name="retrieve_emails").first()
            if task:
                task.enabled = True
                task.save()
        except Exception:
            logger.debug("Could not re-enable retrieve_emails periodic task", exc_info=True)


@receiver(post_delete, sender=ArtifactRelation)
def artifactrelation_delete_callback(sender, **kwargs):
    obj = kwargs["instance"]
    count = (
        ArtifactRelation.objects.filter(artifact=obj.artifact)
        .exclude(pk=obj.pk)
        .count()
    )
    if count == 0:
        obj.artifact.delete()


@receiver(post_save, sender="ngen.TaggedObject")
def audit_taggedobject_change(sender, instance=None, created=False, **kwargs):
    from auditlog.models import LogEntry

    parent = instance.content_object
    if parent is None:
        return

    tag_name = instance.tag.name if instance.tag else "unknown"
    changes = {"tags": ["", f"{'added' if created else 'updated'}: {tag_name}"]}
    LogEntry.objects.log_create(
        instance=parent,
        action=LogEntry.Action.UPDATE,
        changes=json.dumps(changes),
    )


@receiver(post_delete, sender="ngen.TaggedObject")
def audit_taggedobject_remove(sender, instance=None, **kwargs):
    from auditlog.models import LogEntry

    parent = instance.content_object
    if parent is None:
        return

    tag_name = instance.tag.name if instance.tag else "unknown"
    changes = {"tags": ["", f"removed: {tag_name}"]}
    LogEntry.objects.log_create(
        instance=parent,
        action=LogEntry.Action.UPDATE,
        changes=json.dumps(changes),
    )


_m2m_field_map = {}

def _get_m2m_field_map():
    if not _m2m_field_map:
        from ngen.models.constituency import Contact, Network
        from ngen.models.taxonomy import Playbook
        _m2m_field_map[Network.contacts.through] = ("contacts", "contact")
        _m2m_field_map[Contact.users.through] = ("users", "user")
        _m2m_field_map[Playbook.taxonomy.through] = ("taxonomy", "taxonomy")
    return _m2m_field_map


@receiver(m2m_changed)
def audit_m2m_changes(sender, instance, action, pk_set, **kwargs):
    if action not in ("post_add", "post_remove", "post_clear"):
        return

    from auditlog.models import LogEntry

    info = _get_m2m_field_map().get(sender)
    if not info:
        return

    field_name, related_model = info
    if pk_set is not None:
        pks = sorted(pk_set)
    else:
        pks = "(all)"
    changes = {field_name: ["", f"{action} [{related_model}]: {pks}"]}
    LogEntry.objects.log_create(
        instance=instance,
        action=LogEntry.Action.UPDATE,
        changes=json.dumps(changes),
    )



@receiver(pre_save, sender="ngen.Event")
def _store_event_old_case(sender, instance, **kwargs):
    try:
        if instance.pk:
            old = sender.objects.filter(pk=instance.pk).values_list("case_id", flat=True).first()
            instance._old_case_id = old
        else:
            instance._old_case_id = None
    except Exception:
        logger.debug("_store_event_old_case: failed for event %s", instance.pk, exc_info=True)


@receiver(post_save, sender="ngen.Event")
def audit_event_case_link(sender, instance, created, **kwargs):
    try:
        old_case_id = getattr(instance, "_old_case_id", None)
        new_case_id = instance.case_id

        if created and new_case_id:
            _log_event_case_audit(new_case_id, instance, "added")
        elif not created and old_case_id != new_case_id:
            if old_case_id:
                _log_event_case_audit(old_case_id, instance, "removed")
            if new_case_id:
                _log_event_case_audit(new_case_id, instance, "added")
    except Exception:
        logger.debug("audit_event_case_link: failed for event %s", instance.pk, exc_info=True)


def _log_event_case_audit(case_id, event, action):
    from auditlog.models import LogEntry
    from ngen.models.case import Case

    try:
        case = Case.objects.get(pk=case_id)
    except Case.DoesNotExist:
        return

    changes = {
        "events": ["", f"{action} [event]: #{event.pk} ({event.address_value or event.domain or 'no domain'})"],
    }
    LogEntry.objects.log_create(
        instance=case,
        action=LogEntry.Action.UPDATE,
        changes=json.dumps(changes),
    )
