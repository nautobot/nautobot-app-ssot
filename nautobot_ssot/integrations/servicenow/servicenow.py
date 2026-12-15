"""Interactions with ServiceNow APIs."""

import logging

import requests  # pylint: disable=wrong-import-order

from nautobot_ssot.integrations.servicenow.exceptions import AmbiguousReferenceError

# from pysnow import Client
from nautobot_ssot.integrations.servicenow.third_party.pysnow import Client

# from pysnow.exceptions import MultipleResults
from nautobot_ssot.integrations.servicenow.third_party.pysnow.exceptions import MultipleResults

logger = logging.getLogger(__name__)


class ServiceNowClient(Client):
    """Extend the pysnow Client with additional use-case-specific functionality."""

    def __init__(self, instance=None, username=None, password=None, worker=None):
        """Create a ServiceNowClient with the appropriate environment parameters.

        Args:
            instance (str): Either a ServiceNow instance name, used as `<instance>.service-now.com`, or the full
                host name of an instance on another domain, such as `example.servicenowservices.com`.
            username (str): Username to authenticate with.
            password (str): Password to authenticate with.
            worker (Job): Job to log through, if any.
        """
        super().__init__(**self._connection_target(instance), user=username, password=password)

        self.worker = worker

        # When getting records from ServiceNow, for reference fields, only return the sys_id value of the reference,
        # rather than returning a dict of {"link": "https://<instance>.service-now.com/...", "value": <sys_id>}
        # We don't need the link for our purposes, and including it makes it harder to preserve idempotence.
        self.parameters.exclude_reference_link = True

    @staticmethod
    def _connection_target(instance):
        """Return the pysnow keyword arguments that point the client at `instance`.

        A value that contains a dot or a port (`host:port`) is a full host name, so it is passed as `host`. This lets
        the client reach instances outside the service-now.com domain. Any other value is an instance name, so it is
        passed as `instance`. A leading `https://` or `http://` is removed, and so is anything after the host name
        and port. An `http://` value turns SSL off; any other value connects over HTTPS.

        Args:
            instance (str): The instance name or host name, optionally given as a URL.

        Returns:
            dict: Keyword arguments for the pysnow Client: `host` or `instance`, and `use_ssl`.
        """
        value = (instance or "").strip()
        use_ssl = True
        scheme, separator, rest = value.partition("://")
        if separator:
            use_ssl = scheme.lower() != "http"
            value = rest
        value = value.split("/", 1)[0]
        if "." in value or ":" in value:
            return {"host": value, "use_ssl": use_ssl}
        return {"instance": value or None, "use_ssl": use_ssl}

    @property
    def logger(self):
        """Prefer the Job logger when a Job is attached; fallback to the module logger."""
        return self.worker.logger if self.worker is not None else logger

    def all_table_entries(self, table, query=None, fields=None, limit=10000):
        """Iterator over all records in a given table, paginating through the full result set.

        Args:
            table (str): ServiceNow table name.
            query (dict): Optional query filter.
            fields (list): Optional columns to request via `sysparm_fields`; all columns are returned when omitted.
            limit (int): Requested page size (`sysparm_limit`). ServiceNow may return fewer records per response
                than requested, so pages advance by the number of records actually returned and stop on an empty page.
        """
        if not query:
            query = {}
        fields = fields or []
        if self.worker and self.worker.debug:
            self.logger.debug("Getting all entries in table %s matching query %s", table, query)
        offset = 0
        while True:
            count = 0
            page = (
                self.resource(api_path=f"/table/{table}")
                .get(query=query, fields=fields, limit=limit, offset=offset, stream=True)
                .all()
            )
            for record in page:
                count += 1
                yield record
            if count == 0:
                break
            offset += count

    def get_by_sys_id(self, table, sys_id):
        """Get a record with a given sys_id from a given table."""
        return self.get_by_query(table, {"sys_id": sys_id})

    def get_by_query(self, table, query):
        """Get a specific record from a given table.

        Returns None if the query matched nothing, or if ServiceNow rejected the request.

        Raises:
            AmbiguousReferenceError: If more than one record matched. Callers that write a reference field
                must not silently skip the field, so ambiguity is surfaced rather than collapsed to None.
        """
        if self.worker and self.worker.debug:
            self.logger.debug("Querying table %s with query %s", table, query)
        try:
            result = self.resource(api_path=f"/table/{table}").get(query=query).one_or_none()
        except requests.exceptions.HTTPError as exc:
            # Raised if for example we get a 400 response because we're querying a nonexistent table
            self.logger.error("HTTP error encountered: %s", exc)
            return None
        except MultipleResults as exc:
            column, value = next(iter(query.items())) if len(query) == 1 else (str(sorted(query)), query)
            raise AmbiguousReferenceError(table=table, column=column, value=value) from exc

        if not result:
            self.logger.warning("Query %s did not match an object in table %s", query, table)
        return result

    def get_all_by_query(self, table, query, limit=100, raise_on_error=False):
        """Get every record matching a query in a given table.

        Unlike `get_by_query`, this never raises on ambiguity: it is used by the write path, which needs to
        report *which* records collided. The limit is intentionally small; callers only need to distinguish
        zero from one from many, and to name a handful of candidates in an error message.

        Args:
            table (str): ServiceNow table to query.
            query (dict): Column values to match.
            limit (int): Most records to return.
            raise_on_error (bool): Raise an `HTTPError` from ServiceNow instead of returning an empty list. Set
                it when an empty result would be acted on as "no such record".

        Returns:
            list: Matching records, or an empty list if ServiceNow rejected the request and `raise_on_error` is False.

        Raises:
            requests.exceptions.HTTPError: If ServiceNow rejected the request and `raise_on_error` is True.
        """
        if self.worker and self.worker.debug:
            self.logger.debug("Querying table %s for all records matching query %s", table, query)
        try:
            return list(self.resource(api_path=f"/table/{table}").get(query=query, limit=limit).all())
        except requests.exceptions.HTTPError as exc:
            if raise_on_error:
                raise
            self.logger.error("HTTP error encountered: %s", exc)
            return []
