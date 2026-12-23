import re
from urllib.parse import urlsplit, urlunsplit

import magic
from constance import settings, config
from django.utils.text import slugify

from project import settings as project_settings

# A url inside a value, which may be a list of them separated by "," or ";".
# The userinfo runs up to the last "@" before the path, and in it those two
# and the "@" itself are part of the password; the "//" of the next url of a
# list is what keeps the userinfo of one from running into the other
URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://(?:[^\s/?#]*@)?[^\s,;]+")
SECRET_KEYS = ("password", "secret", "token", "apikey", "api_key")


def mask_url_credentials(url):
    """
    The url with its password, if it has one, masked. Parsed as a url rather
    than matched, so a password with an "@" in it is masked whole.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if parts.password is None:
        return url
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{parts.username or ''}:******@{host}"
    try:
        if parts.port is not None:
            netloc += f":{parts.port}"
    except ValueError:
        pass
    return urlunsplit(parts._replace(netloc=netloc))


def mask_secrets(value):
    """
    The environment values shown with the settings describe connections, and
    a connection url or dict may carry a password: it is shown masked.
    """
    if isinstance(value, str):
        return URL.sub(lambda match: mask_url_credentials(match.group(0)), value)
    if isinstance(value, dict):
        return {
            key: (
                "******"
                if any(word in str(key).lower() for word in SECRET_KEYS) and inner
                else mask_secrets(inner)
            )
            for key, inner in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [mask_secrets(inner) for inner in value]
    return value


def get_settings():
    setting_list = []
    for key, options in settings.CONFIG.items():
        default, help_text = options[0], options[1]
        data = {
            "key": key,
            "default": (
                "******"
                if key in project_settings.CONSTANCE_CONFIG_PASSWORDS
                else default
            ),
            "help_text": help_text,
            "value": (
                "******"
                if key in project_settings.CONSTANCE_CONFIG_PASSWORDS
                else getattr(config, key)
            ),
            "value_type": type(default).__name__,
            "editable": True,
            "group": project_settings.CONSTANCE_GROUPS.get(key, "Other"),
        }
        setting_list.append(data)

    for key, value in project_settings.ENVIRON_CONFIG.items():
        if key not in settings.CONFIG:
            value_type = type(value).__name__
            value = mask_secrets(value)
            data = {
                "key": key,
                "default": value,
                "help_text": "",
                "value": value,
                "value_type": value_type,
                "editable": False,
                "group": "Environment / Static",
            }
            setting_list.append(data)

    return setting_list


def slugify_underscore(text):
    return slugify(text.strip()).replace("-", "_")


def get_mime_type(file):
    """
    Get MIME by reading the header of the file already opened.
    """
    initial_pos = file.tell()
    file.seek(0)
    mime_type = magic.from_buffer(file.read(2048), mime=True)
    file.seek(initial_pos)
    return mime_type


def clean_list(input_list):
    """
    Remove None and empty values from a list
    """
    return [item for item in input_list if item not in (None, "", [], {}, ())]
