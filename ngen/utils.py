import re

import magic
from constance import settings, config
from django.utils.text import slugify

from project import settings as project_settings

# user:password@ inside a connection url
URL_CREDENTIALS = re.compile(r"(?<=://)([^/@:]*):([^/@]*)@")
SECRET_KEYS = ("password", "secret", "token", "apikey", "api_key")


def mask_secrets(value):
    """
    The environment values shown with the settings describe connections, and
    a connection url or dict may carry a password: it is shown masked.
    """
    if isinstance(value, str):
        return URL_CREDENTIALS.sub(r"\1:******@", value)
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
