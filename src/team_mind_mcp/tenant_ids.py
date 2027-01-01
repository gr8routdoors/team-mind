"""Rules for tenant ids, which are also the names of the tenants' data folders."""

import os
import re
import unicodedata

_MAX_BYTES = 200
_REFUSED_SIGNS = '/\\:*?"<>|~'
# Invisible, but part of the spelling in some languages, such as Persian.
_JOINERS = "\u200c\u200d"
_WIDE_SPACE = "\u3000"  # Between the parts of a Japanese name.
# Windows keeps these names for devices, whatever extension follows.
_DEVICE_NAME = re.compile(
    r"(con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9¹²³]) *(\..*)?",
    re.IGNORECASE,
)


class InvalidTenantIdError(ValueError):
    """The tenant id can't name a folder of its own."""


def check_new_tenant_id(tenant_id: object) -> None:
    """Check that the id can name a folder on any system.

    Raises:
        InvalidTenantIdError: It can't.
    """
    if not isinstance(tenant_id, str) or not _is_portable_folder_name(tenant_id):
        raise InvalidTenantIdError(
            f"Invalid tenant id {str(tenant_id)[:50]!r}. It becomes a folder name, so "
            f"it can't be empty, take more than {_MAX_BYTES} bytes, contain any of "
            f"{' '.join(_REFUSED_SIGNS)} or an invisible character, start with a "
            "space, end with a dot or space, or be a name that Windows reserves, such "
            "as CON."
        )


def _is_portable_folder_name(name: str) -> bool:
    return (
        0 < len(name) <= _MAX_BYTES
        and all(map(_is_allowed, name))
        and len(name.encode()) <= _MAX_BYTES
        and name[0] != " "
        and name[-1] not in ". "
        and not _DEVICE_NAME.fullmatch(name)
    )


def _is_allowed(char: str) -> bool:
    if char in _JOINERS or char == _WIDE_SPACE:
        return True
    return char.isprintable() and char not in _REFUSED_SIGNS


def may_share_a_folder(tenant_id: str, other: str) -> bool:
    """Whether some disk would give both ids the same folder.

    Some disks ignore case, joiners, and how an accented letter is encoded.
    """
    return _comparable(tenant_id) == _comparable(other)


def _comparable(tenant_id: str) -> str:
    visible = tenant_id.translate(dict.fromkeys(map(ord, _JOINERS)))
    folded = unicodedata.normalize("NFC", visible).casefold()
    return unicodedata.normalize("NFC", folded)


def tenant_folder(tenants_dir: str, tenant_id: str) -> str:
    """Return the path of a registered tenant's folder.

    Tenants registered before the rules for new ids existed are still served, as
    long as the id names a folder directly inside ``tenants_dir`` on this system.

    Raises:
        InvalidTenantIdError: The id leads anywhere else.
    """
    tenants_dir = os.path.abspath(tenants_dir)
    folder = os.path.abspath(os.path.join(tenants_dir, tenant_id))
    if os.path.split(folder) != (tenants_dir, tenant_id):
        raise InvalidTenantIdError(
            f"Invalid tenant id {tenant_id[:50]!r}: it doesn't name a folder."
        )
    return folder
