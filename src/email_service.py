"""Outlook email service."""

from __future__ import annotations

import logging
import re

from O365 import Account
from O365.message import Message

from .credentials import CredentialStore

logger = logging.getLogger(__name__)


class Outlook:
    """Class for the working with MS 365 graphQL API with O365 lib.

    https://github.com/O365/python-o365#usage

    Credentials must contain the following:
        client_id (str): Azure app client_id
        client_secret (str): Azure app client secret (value)
        tenant_id (str): Azure app tenant_id
        login (str): Email that registered in Azure app with correct access rights
    """

    __slots__ = ["_client_id", "_client_secret", "_tenant_id", "_email", "account"]

    def __init__(self, bw_item_id: str) -> None:
        """Initiation process."""
        credentials = CredentialStore().get_credentials_sync(bw_item_id)
        if not credentials or not all(
            [credentials.client_id, credentials.client_secret, credentials.tenant_id]
        ):
            raise ValueError(
                f"Bitwarden item {bw_item_id} is missing required client_id, "
                "client_secret, or tenant_id custom fields"
            )
        self._client_id = credentials.client_id
        self._client_secret = credentials.client_secret
        self._tenant_id = credentials.tenant_id
        self._email = credentials.username
        self.account = Account(
            (self._client_id, self._client_secret),
            auth_flow_type='credentials',
            tenant_id=self._tenant_id,
        )
        self.account.authenticate()

    def search_messages_by_filter_and_sort(self, **kwargs) -> list[Message]:
        """Retrieve emails in sorted order.

        Args:
            **kwargs: Additional keyword arguments.
                folder_name (str): Name of the folder from which to retrieve emails.
                subject (str): Subject filter for emails.
                from_email (str): Sender email filter for emails.
                to (str): Recipient email filter for emails.
                after (datetime): Filter for emails received after this datetime.
                before (datetime): Filter for emails received before this datetime.
                unread (bool): Filter for unread emails.
                has_attachments (bool): Filter for emails with attachments.
                pattern_by_subject (str): Regex pattern to match against email subject.
                pattern_by_attachment (str): Regex pattern to match against attachment names.

        Returns:
            list[Message]: List of messages retrieved.
        """
        folder_name = kwargs.get('folder_name', 'Inbox')
        subject = kwargs.get('subject')
        from_email = kwargs.get('from_email')
        after = kwargs.get('after')
        before = kwargs.get('before')
        unread = kwargs.get('unread')
        has_attachments = kwargs.get('has_attachments')
        pattern_by_subject = kwargs.get('pattern_by_subject')
        pattern_by_attachment = kwargs.get('pattern_by_attachment')

        mailbox = self.account.mailbox(resource=self._email)

        if folder_name.lower() == 'inbox':
            folder = mailbox.inbox_folder()
        else:
            folder = mailbox.get_folder(folder_name=folder_name)

        query = folder.new_query()
        has_filter = False

        def _add(condition_fn):
            nonlocal has_filter
            if has_filter:
                query.chain('and')
            condition_fn()
            has_filter = True

        if from_email:
            _add(lambda: query.on_attribute('from/emailAddress/address').equals(from_email))
        if subject:
            _add(lambda: query.on_attribute('subject').contains(subject))
        if after:
            _add(lambda: query.on_attribute('receivedDateTime').greater(after))
        if before:
            _add(lambda: query.on_attribute('receivedDateTime').less(before))
        if unread is not None:
            _add(lambda: query.on_attribute('isRead').equals(not unread))
        if has_attachments is not None:
            _add(lambda: query.on_attribute('hasAttachments').equals(has_attachments))

        emails = list(folder.get_messages(query=query if has_filter else None))

        if pattern_by_subject:
            emails = [e for e in emails if e.subject and re.search(pattern_by_subject, e.subject)]
        if pattern_by_attachment:
            emails = [
                e for e in emails
                if any(re.search(pattern_by_attachment, a.name or '') for a in (e.attachments or []))
            ]

        return sorted(emails, key=lambda x: x.received, reverse=True)
