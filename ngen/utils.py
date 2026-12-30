import re
from urllib.parse import unquote

import magic
from constance import settings, config
from django.utils.text import slugify

from project import settings as project_settings

# A url inside a value, which may be a list of them separated by "," or ";".
# One url ends where the next begins: a "," or ";" is a separator only when
# another url follows it, and anywhere else, in the password or in the query,
# it is part of the url it is in
SCHEME = r"[A-Za-z][A-Za-z0-9+.-]*://"
URL = re.compile(rf"{SCHEME}(?:(?![,;]\s*{SCHEME})\S)+")
SECRET_KEYS = ("password", "secret", "token", "apikey", "api_key")
MASK = "******"


def is_secret(key):
    return any(word in str(key).lower() for word in SECRET_KEYS)


def mask_query_secrets(query):
    """
    The query of a url with the values of its secret parameters masked, as in
    "redis://host:6379/0?password=...", which the clients take as well as the
    userinfo. Everything else is left as it was written.
    """
    pairs = []
    for pair in query.split("&"):
        name, equals, value = pair.partition("=")
        if equals and value and is_secret(unquote(name)):
            pair = f"{name}={MASK}"
        pairs.append(pair)
    return "&".join(pairs)


def mask_url_credentials(url):
    """
    The url with its password, if it has one, masked, in the userinfo and in
    the query. Only those two stretches are rewritten, in place: the rest of
    the url, a list of hosts or anything a parser would refuse or tidy up
    included, is left as it was written. The userinfo ends at the last "@"
    of the authority, so a password with an "@" in it is masked whole.
    """
    scheme, separator, rest = url.partition("://")
    if not separator:
        return url
    end = min((rest.index(mark) for mark in "/?#" if mark in rest), default=len(rest))
    authority, rest = rest[:end], rest[end:]
    userinfo, at, host = authority.rpartition("@")
    user, colon, _ = userinfo.partition(":")
    if at and colon:
        authority = f"{user}:{MASK}@{host}"
    rest, hash_mark, fragment = rest.partition("#")
    path, question_mark, query = rest.partition("?")
    query = mask_query_secrets(query)
    return f"{scheme}://{authority}{path}{question_mark}{query}{hash_mark}{fragment}"


def mask_secrets(value):
    """
    The environment values shown with the settings describe connections, and
    a connection url or dict may carry a password: it is shown masked.
    """
    if isinstance(value, str):
        return URL.sub(lambda match: mask_url_credentials(match.group(0)), value)
    if isinstance(value, dict):
        return {
            key: MASK if is_secret(key) and inner else mask_secrets(inner)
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
