"""social-auth pipeline step: map the pocket-id `groups` claim to NetBox superuser.

Runs after `user_details` on every SSO login. Membership in the group named by
SOCIAL_AUTH_OIDC_SUPERUSER_GROUP (default `admins`) sets is_superuser (and
is_staff on NetBox versions whose User model still has it); leaving the group
clears them at the next login.
"""
import logging

logger = logging.getLogger('netbox.auth.oidc_groups')


def _groups_claim(backend, response):
    """The `groups` claim: userinfo (`response`) first, then the id_token."""
    groups = response.get('groups') if response else None
    if groups is None:
        id_token = getattr(backend, 'id_token', None)
        if id_token:
            groups = id_token.get('groups')
    return groups


def set_superuser(backend, user, response, *args, **kwargs):
    if backend.name != 'oidc' or user is None:
        return

    groups = _groups_claim(backend, response)
    if groups is None:
        # Scope or client misconfiguration: leave the flags alone rather than
        # demoting everyone.
        logger.warning(
            "OIDC login for %s carried no 'groups' claim; superuser flags unchanged", user.username
        )
        return
    if isinstance(groups, str):
        groups = [groups]
    if not isinstance(groups, (list, tuple, set)):
        logger.warning(
            "OIDC login for %s: 'groups' claim has unexpected type %s; superuser flags unchanged",
            user.username,
            type(groups).__name__,
        )
        return

    wanted = backend.setting('SUPERUSER_GROUP', 'admins') in groups
    # NetBox 4.5+ User models have no is_staff (earlier versions did), so set
    # only the flags this NetBox's model actually has.
    fields = [f for f in ('is_superuser', 'is_staff') if hasattr(user, f)]
    if all(getattr(user, f) == wanted for f in fields):
        return

    for f in fields:
        setattr(user, f, wanted)
    user.save(update_fields=fields)
    logger.info("OIDC login: set %s=%s for %s", "/".join(fields), wanted, user.username)
