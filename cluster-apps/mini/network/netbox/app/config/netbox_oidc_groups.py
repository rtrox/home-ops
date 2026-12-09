"""social-auth pipeline step: map the pocket-id `groups` claim to NetBox superuser.

Runs after `user_details` on every SSO login. Membership in the group named by
SOCIAL_AUTH_OIDC_SUPERUSER_GROUP (default `admins`) sets is_superuser and
is_staff; leaving the group clears both at the next login.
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
    if user.is_superuser == wanted and user.is_staff == wanted:
        return

    user.is_superuser = wanted
    user.is_staff = wanted
    user.save(update_fields=['is_superuser', 'is_staff'])
    logger.info("OIDC login: set is_superuser/is_staff=%s for %s", wanted, user.username)
