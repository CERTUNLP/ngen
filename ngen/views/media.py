from urllib.parse import quote

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse
from django.utils.http import content_disposition_header
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from ngen.media import SIGNATURE_PARAM, MediaFile, SignatureExpired

# What a file may do if a browser ends up showing it as a document of the
# origin of the api: nothing. Its scripts do not run (sandbox, and no source
# is allowed), it loads nothing from elsewhere and nothing may frame it. An
# svg still draws, as a document and inside an <img>, with its own styles.
PUBLIC_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "frame-ancestors 'none'; sandbox"
)
PRIVATE_CSP = "default-src 'none'; frame-ancestors 'none'; sandbox"


class MediaView(APIView):
    """
    Serves a file under MEDIA_ROOT to whoever may read it: anyone for the
    public files, the holder of a signed link, or a user whose credentials
    give access to the object the file belongs to. See ngen.media.

    Credentials are checked first, as for any view: a request that carries a
    stale token is refused before its signature is looked at. The browser
    opens a signed link without a token, so this only concerns api clients.
    """

    permission_classes = [AllowAny]
    throttle_scope = "media"
    schema = None  # not part of the api of the objects

    def get(self, request, path):
        media_file = MediaFile(path)
        absolute = media_file.path
        if absolute is None:
            raise Http404
        if media_file.is_public:
            # Inline only the images, anything else is a download. An svg is
            # an image that may carry scripts: the policy keeps them from
            # running when the file is opened on its own
            response = FileResponse(
                self.open(absolute),
                content_type=media_file.content_type,
                as_attachment=not media_file.is_image,
                filename=media_file.download_name,
            )
            response["Content-Security-Policy"] = PUBLIC_CSP
            response["X-Content-Type-Options"] = "nosniff"
            return response
        try:
            signed = media_file.is_signature_valid(
                request.query_params.get(SIGNATURE_PARAM)
            )
            expired = False
        except SignatureExpired:
            signed, expired = False, True
        if signed:
            return self.download(absolute, media_file)
        user = request.user
        if user.is_authenticated and media_file.may_be_read_by(user):
            return self.download(absolute, media_file)
        if expired:
            # Tells the client the link was right and a fresh one is needed
            return Response(
                {"detail": "The link has expired, reload the page to get a new one."},
                status=status.HTTP_410_GONE,
            )
        # Not found, not forbidden: whether the file exists is not for
        # whoever may not read it
        raise Http404

    @staticmethod
    def open(absolute):
        # A file removed since it was looked for is not found, like any other
        try:
            return open(absolute, "rb")
        except OSError as error:
            raise Http404 from error

    @staticmethod
    def download(absolute, media_file):
        # Always as a download: an HTML evidence file must not run in the
        # browser with the origin of the api
        if settings.MEDIA_X_ACCEL_REDIRECT:
            response = HttpResponse(content_type=media_file.content_type)
            response["X-Accel-Redirect"] = (
                f"{settings.MEDIA_X_ACCEL_LOCATION}{quote(media_file.name)}"
            )
            response["Content-Disposition"] = content_disposition_header(
                as_attachment=True, filename=media_file.download_name
            )
        else:
            response = FileResponse(
                MediaView.open(absolute),
                content_type=media_file.content_type,
                as_attachment=True,
                filename=media_file.download_name,
            )
        # The link that reaches here may sit in a log: what it serves must
        # not be kept by a shared cache
        response["Cache-Control"] = "private, no-store"
        response["Content-Security-Policy"] = PRIVATE_CSP
        response["X-Content-Type-Options"] = "nosniff"
        return response
