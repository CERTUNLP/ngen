from urllib.parse import quote

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse
from django.utils.http import content_disposition_header
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed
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

    The frontend fetches a file through its signed link, and its requests
    carry the token of the session, which may have just expired: credentials
    that are not valid any more do not hide a signature that is. Without one
    they are refused as anywhere else (401), so the client renews its token
    and asks again; the answer is the same whether the file exists or not.
    """

    permission_classes = [AllowAny]
    throttle_scope = "media"
    schema = None  # not part of the api of the objects
    http_method_names = ["get", "head"]

    def perform_authentication(self, request):
        # Not refused yet: get() decides, once it knows about the signature
        try:
            request.user
        except AuthenticationFailed as error:
            request.failed_authentication = error

    def get(self, request, path):
        media_file = MediaFile(path)
        absolute = media_file.path
        if absolute is not None and media_file.is_public:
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
            if absolute is None:
                raise Http404
            return self.download(absolute, media_file)
        failed = getattr(request, "failed_authentication", None)
        if failed is not None and not media_file.is_in_public_folder:
            # Whether the file is there or not: the answer says nothing of it
            raise failed
        if absolute is None:
            raise Http404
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
        # A file removed since it was looked for is not found, like any other.
        # Anything else (permissions, the disk) is an error to be seen
        try:
            return open(absolute, "rb")
        except (FileNotFoundError, NotADirectoryError) as error:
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
