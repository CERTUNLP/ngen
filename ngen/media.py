"""
Access to the files under MEDIA_ROOT.

Nothing there is served by the web server any more: the files are the
evidence of the events and cases and the attachments of the emails, and
only the users who may read the object they belong to may download them.
The exception is the config folder, which is public: it holds the team logo
and nothing else is written there. Only the logo upload and the TEAM_LOGO
setting write to it, both for whoever administers the configuration; the
evidence is stored under evidence/ and the attachments under their own
folder, by paths the application builds, never the client.

The links the API hands out carry a signature that expires, so that a file
can be reached through a plain link, without the token sent on the API
calls; a client that does send its credentials needs no signature, and
that is how the frontend downloads a file.
"""

import mimetypes
import os
import re

from django.conf import settings
from django.core import signing
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.storage import default_storage

from ngen import models

PUBLIC_PREFIX = f"{settings.CONSTANCE_FILE_ROOT}/"
EVIDENCE_PREFIX = "evidence/"
ATTACHMENTS_PREFIX = f"{settings.EMAIL_ATTACHMENTS_FILE_ROOT}/"
SIGNATURE_PARAM = "sig"

_signer = signing.TimestampSigner(salt="ngen.media")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def sign(name):
    """Signature of a media path, valid for MEDIA_URL_MAX_AGE seconds"""
    return _signer.sign(name)[len(name) + 1 :]


class SignatureExpired(Exception):
    """A signature that was valid once: whoever holds it did have access"""


def is_signature_valid(name, signature):
    if not signature:
        return False
    try:
        value = _signer.unsign(
            f"{name}:{signature}", max_age=settings.MEDIA_URL_MAX_AGE
        )
    except signing.SignatureExpired as error:
        # Only when the signature itself is right: a forged one is just bad
        try:
            _signer.unsign(f"{name}:{signature}")
        except signing.BadSignature:
            return False
        raise SignatureExpired from error
    except signing.BadSignature:
        return False
    return value == name


def signed_url(field_file, request=None):
    """URL of a FieldFile with the signature that lets the holder download it"""
    if not field_file:
        return None
    url = f"{field_file.url}?{SIGNATURE_PARAM}={sign(field_file.name)}"
    return request.build_absolute_uri(url) if request else url


class MediaFile:
    """
    A file under MEDIA_ROOT asked for by the path of its URL. The path is
    taken as is: one that needs normalizing (dots, double slashes) is not a
    path the api ever handed out, so it is treated as not found rather than
    resolved, which is what would let "config/../evidence/x" pass as public.
    """

    def __init__(self, name):
        self.name = name
        self._evidence = None
        self._evidence_resolved = False

    @property
    def path(self):
        try:
            path = default_storage.path(self.name)
        except (SuspiciousFileOperation, ValueError):
            return None
        if os.path.relpath(path, settings.MEDIA_ROOT) != self.name:
            return None
        return path if os.path.isfile(path) else None

    @property
    def is_in_public_folder(self):
        """By its name alone, whether or not there is such a file"""
        return self.name.startswith(PUBLIC_PREFIX)

    @property
    def is_public(self):
        """
        A file of the public folder, and really in it: a link left there is
        not followed out of the folder, or it would hand out to anyone the
        evidence it points to
        """
        if not self.is_in_public_folder:
            return False
        path = self.path
        if path is None:
            return False
        folder = os.path.realpath(os.path.join(settings.MEDIA_ROOT, PUBLIC_PREFIX))
        return os.path.realpath(path).startswith(folder + os.sep)

    @property
    def is_image(self):
        return self.content_type.startswith("image/")

    def is_signature_valid(self, signature):
        return is_signature_valid(self.name, signature)

    @property
    def evidence(self):
        if not self._evidence_resolved:
            self._evidence_resolved = True
            if self.name.startswith(EVIDENCE_PREFIX):
                self._evidence = (
                    models.Evidence.objects.filter(file=self.name)
                    .select_related("content_type")
                    .first()
                )
        return self._evidence

    def may_be_read_by(self, user):
        """
        Whether an authenticated user may download the file: the evidence of
        the events and cases they can see, the attachments of the emails they
        can see
        """
        if self.name.startswith(EVIDENCE_PREFIX):
            if self.evidence is None:
                return False
            if user.has_perm("ngen.view_evidence"):
                return True
            if user.has_perm("ngen.view_evidence_network_admin"):
                return self._is_evidence_of_their_networks(user)
            return False
        if self.name.startswith(ATTACHMENTS_PREFIX):
            return user.has_perm("ngen.view_emailmessage")
        return False

    def _is_evidence_of_their_networks(self, user):
        related = self.evidence.content_object
        if isinstance(related, models.Event):
            events = models.Event.objects.filter(pk=related.pk)
        elif isinstance(related, models.Case):
            events = related.events.all()
        elif isinstance(related, models.Announcement):
            # an announcement is addressed to a network
            return models.Network.objects.filter(
                pk=related.network_id, contacts__users=user
            ).exists()
        else:
            return False
        return events.filter(network__contacts__users=user).exists()

    @property
    def content_type(self):
        return mimetypes.guess_type(self.name)[0] or "application/octet-stream"

    @property
    def download_name(self):
        """The name the browser saves the file with: the original one if known"""
        name = os.path.basename(self.name)
        if self.evidence is not None and self.evidence.original_filename:
            name = os.path.basename(self.evidence.original_filename) or name
        # A control character in the name would break the header
        return _CONTROL_CHARS.sub("", name) or "download"
