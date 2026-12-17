from .models import EditorialContent

Status = EditorialContent.Status

# Messages are mirrored word for word in the dashboard (editorialPermissions.ts):
# change both together.

def is_admin(user):
    return getattr(user,'role',None) == 'admin'

def is_author(user,content):
    return content.contributor_id == user.id

def get_view_denial(user,content):
    if is_author(user,content):
        return None

    if not is_admin(user):
        return 'You do not have permission to access this content.'

    if content.status == Status.DRAFT:
        return "Draft are only visible to their author"

    return None


REJECTED_IS_FINAL = "Rejected content is final and can't be changed. You can still delete it."


def get_edit_denial(user,content):
    status = content.status

    if is_author(user,content):
        # admins edit their own content in any status; contributors while it's
        # theirs to change, including in review (it stays pending, and the
        # reviewer sees it was edited after submission)
        if is_admin(user) or status in (Status.DRAFT, Status.PENDING, Status.CHANGES_REQUESTED):
            return None

        if status == Status.REJECTED:
            return REJECTED_IS_FINAL

        return 'Published or archived content can only be changed by an admin. Contact an admin if changes are needed.'

    if not is_admin(user):
        return 'You do not have permission to edit this content.'

    # admin editing someone else's content
    if status in (Status.PENDING,Status.PUBLISHED,Status.ARCHIVED):
        return None

    if status == Status.CHANGES_REQUESTED:
        return 'This content is back with its author for changes.'

    if status == Status.REJECTED:
        return "Rejected content is final and can't be changed."

    return 'Drafts can only be edited by their author.'


def get_delete_denial(user,content):
    status = content.status

    if is_author(user,content):
        allowed = (Status.DRAFT, Status.CHANGES_REQUESTED, Status.REJECTED)
        if is_admin(user):
            allowed += (Status.ARCHIVED,)

        if status in allowed:
            return None

        if status == Status.PENDING:
            return 'This content is pending review. Withdraw it from review before deleting.'

        if status == Status.PUBLISHED and is_admin(user):
            return 'Published content must be archived before it can be deleted.'

        return 'Published or archived content can only be removed by an admin. Contact an admin if needed.'

    if not is_admin(user):
        return 'You do not have permission to delete this content.'

    # admin deleting someone else's content
    if status in (Status.CHANGES_REQUESTED, Status.REJECTED, Status.ARCHIVED):
        return None

    if status == Status.PUBLISHED:
        return 'Published content must be archived before it can be deleted.'

    if status == Status.PENDING:
        return 'Pending content cannot be deleted. Reject it instead if it should not be published.'

    return 'Drafts can only be deleted by their author.'


def get_transition_denial(user,content,transition):
    status = content.status
    author = is_author(user,content)
    admin = is_admin(user)

    if transition == 'submit':
        if not author:
            return 'Only the author can submit this content for review.'
        if status == Status.REJECTED:
            return "Rejected content is final and can't be resubmitted."
        if status not in (Status.DRAFT,Status.CHANGES_REQUESTED):
            return 'Only drafts, or content sent back for changes, can be submitted for review.'
        return None

    if transition == 'withdraw':
        if not author:
            return 'Only the author can withdraw this content from review.'
        if status != Status.PENDING:
            return 'Only content pending review can be withdrawn.'
        return None

    if transition == 'publish':
        if not admin:
            return 'Only admins can publish content.'
        allowed = (Status.DRAFT,Status.PENDING) if author else (Status.PENDING,)

        if status in allowed:
            return None

        if status == Status.CHANGES_REQUESTED:
            return 'Content sent back for changes must be resubmitted by its author before it can be published.'

        if status == Status.REJECTED:
            return "Rejected content is final and can't be published."

        if status == Status.ARCHIVED:
            return 'Archived content must be restored, not published.'

        if status == Status.PUBLISHED:
            return 'This content is already published.'

        return 'Drafts must be submitted by their author before they can be published.'

    if transition == 'request_changes':
        if not admin:
            return 'Only admins can request changes.'
        if status != Status.PENDING:
            return 'Only content pending review can be sent back for changes.'
        return None

    if transition == 'reject':
        if not admin:
            return 'Only admins can reject content.'
        if status != Status.PENDING:
            return 'Only content pending review can be rejected.'
        return None

    if transition == 'archive':
        if not admin:
            return 'Only admins can archive content.'
        if status != Status.PUBLISHED:
            return 'Only published content can be archived.'
        return None

    if transition == 'restore':
        if not admin:
            return 'Only admins can restore content.'
        if status != Status.ARCHIVED:
            return 'Only archived content can be restored.'
        return None

    return 'Unknown action.'
