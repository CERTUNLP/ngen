import base64
import logging
import os
import re
from datetime import date, datetime

import bleach
from constance import config
from django import template
from django.conf import settings
from django.utils import timezone
from django.utils.formats import localize
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django_bleach.utils import get_bleach_default_options

register = template.Library()
logger = logging.getLogger(__name__)

# What a report may say about the event it describes. Values are scalars taken
# here, one by one: the text of a report or the notes of an event is data that
# came in through the api, never a template to compile
EVENT_PLACEHOLDERS = {
    "address": lambda event: event.address,
    "address_value": lambda event: event.address_value,
    "cidr": lambda event: event.cidr,
    "domain": lambda event: event.domain,
    "network": lambda event: event.network,
    "date": lambda event: event.date,
    "created": lambda event: event.created,
    "uuid": lambda event: event.uuid,
    "id": lambda event: event.id,
    "taxonomy": lambda event: event.taxonomy,
    "feed": lambda event: event.feed,
    "tlp": lambda event: event.tlp,
    "priority": lambda event: event.priority,
}

PLACEHOLDER = re.compile(r"{{\s*event\.([A-Za-z_][A-Za-z0-9_]*)\s*}}")
# What else is written as a template: a filter, a tag, a field of a field.
# One with a brace inside is not seen, so that a text full of unclosed ones
# is read in one pass
TEMPLATE_SYNTAX = re.compile(r"{{[^{}]*}}|{%[^{}]*%}")


@register.filter(is_safe=True)
def render_report_content(html, event):
    """
    Fill the ``{{ event.<field> }}`` placeholders of a report text.

    Only the fields of EVENT_PLACEHOLDERS are filled, escaped, and anything
    else is left as written. The text gets the same cleaning the report
    fields get on save, so that the notes of an event, which are stored as
    written, reach the mail with the same allowed tags. Cleaned after the
    filling: a placeholder inside an attribute could otherwise complete a
    link into a script once the cleaning is done.
    """

    def fill(match):
        getter = EVENT_PLACEHOLDERS.get(match.group(1))
        if getter is None:
            return match.group(0)
        value = getter(event)
        if value is None:
            return ""
        if isinstance(value, datetime) and timezone.is_aware(value):
            value = timezone.localtime(value)
        if isinstance(value, date):
            value = localize(value)
        return escape(str(value))

    text = str(html or "")
    # Left as written: a report that used another expression (an unknown
    # field, a filter, a tag) shows it to its recipients, so each one is
    # worth a line in the log. Looked for in the text as stored, not in the
    # values filled in
    for left in TEMPLATE_SYNTAX.findall(text):
        match = PLACEHOLDER.fullmatch(left)
        if match is None or match.group(1) not in EVENT_PLACEHOLDERS:
            logger.warning("Report expression not filled: %r", left[:200])
    filled = PLACEHOLDER.sub(fill, text)
    return mark_safe(bleach.clean(filled, **get_bleach_default_options()))


@register.simple_tag
def mail_logo():
    if config.TEAM_LOGO_URL:
        return config.TEAM_LOGO_URL
    else:
        return encode_static(settings.LOGO_WIDE_PATH)


@register.simple_tag
def encode_static(path, encoding="base64", file_type="image"):
    """
    a template tag that returns a encoded string representation of a staticfile
    Usage::
        {% encode_static path [encoding] %}
    Examples::
        <img src="{% encode_static 'path/to/img.png' %}">
    """
    try:
        ext = path.split(".")[-1]
        file_str = get_file_data(path)
        return "data:{0}/{1};{2},{3}".format(
            file_type, ext, encoding, base64.b64encode(file_str).decode()
        )
    except IOError:
        return ""


@register.simple_tag
def get_encoded_logo():
    return encode_static(settings.LOGO_WIDE_PATH)


@register.simple_tag
def get_matching_report(taxonomy, lang):
    return taxonomy.get_matching_report(lang)


def get_file_data(file_path):
    """
    Read a file of the media or static tree. Anything else is refused: the
    tag turns the file into a data uri that ends up in outbound mail.
    """
    allowed_roots = [
        os.path.realpath(root)
        for root in (settings.MEDIA_ROOT, getattr(settings, "STATIC_ROOT", None))
        if root
    ]
    real_path = os.path.realpath(file_path)
    if not any(os.path.commonpath([root, real_path]) == root for root in allowed_roots):
        raise IOError("file outside of the media and static roots")
    with open(real_path, "rb") as f:
        return f.read()
