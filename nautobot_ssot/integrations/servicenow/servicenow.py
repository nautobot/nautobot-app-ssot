"""Interactions with ServiceNow APIs."""

import logging

import requests  # pylint: disable=wrong-import-order
from oauthlib.oauth2 import BackendApplicationClient, LegacyApplicationClient, OAuth2Error, TokenExpiredError
from requests.auth import HTTPBasicAuth
from requests_oauthlib import OAuth2Session

from nautobot_ssot.integrations.servicenow.exceptions import AmbiguousReferenceError, ServiceNowAuthenticationError

# from pysnow import Client
from nautobot_ssot.integrations.servicenow.third_party.pysnow import Client

# from pysnow.exceptions import MultipleResults
from nautobot_ssot.integrations.servicenow.third_party.pysnow.exceptions import MultipleResults

logger = logging.getLogger(__name__)

AUTH_BASIC = "basic"
AUTH_OAUTH_PASSWORD = "oauth_password"  # noqa: S105  # names an auth method, not a password
AUTH_OAUTH_CLIENT_CREDENTIALS = "oauth_client_credentials"
AUTH_API_KEY = "api_key"

AUTH_METHOD_LABELS = {
    AUTH_BASIC: "Username and password",
    AUTH_OAUTH_PASSWORD: "OAuth (password grant)",
    AUTH_OAUTH_CLIENT_CREDENTIALS: "OAuth (client credentials grant)",
    AUTH_API_KEY: "API key",
}

API_KEY_HEADER = "x-sn-apikey"

# Seconds to wait for ServiceNow's token endpoint, matching pysnow's timeout for table requests.
TOKEN_REQUEST_TIMEOUT = 60


def select_auth_method(username=None, password=None, client_id=None, client_secret=None, api_key=None):
    """Pick the authentication method from the credentials that are present.

    An API key wins; a client ID and secret mean OAuth, using the password grant when a username and password
    are also given and the client credentials grant otherwise; a username and password alone mean basic auth.

    Raises:
        ServiceNowAuthenticationError: If the credentials do not add up to any method.
    """
    if api_key:
        return AUTH_API_KEY
    if client_id or client_secret:
        if not (client_id and client_secret):
            raise ServiceNowAuthenticationError("OAuth needs both a client ID and a client secret.")
        return AUTH_OAUTH_PASSWORD if (username and password) else AUTH_OAUTH_CLIENT_CREDENTIALS
    if username and password:
        return AUTH_BASIC
    raise ServiceNowAuthenticationError(
        "No ServiceNow credentials found. Provide an API key, an OAuth client ID and secret, "
        "or a username and password."
    )


# The credentials each method uses; any others that are present are ignored.
CREDENTIALS_USED = {
    AUTH_API_KEY: {"api_key"},
    AUTH_OAUTH_PASSWORD: {"client_id", "client_secret", "username", "password"},
    AUTH_OAUTH_CLIENT_CREDENTIALS: {"client_id", "client_secret"},
    AUTH_BASIC: {"username", "password"},
}


def unused_credentials(auth_method, **credentials):
    """Return the names of the credentials that are present but not used by `auth_method`, sorted."""
    return sorted(name for name, value in credentials.items() if value and name not in CREDENTIALS_USED[auth_method])


class VerifyEachRequestMixin:
    """Send the session's TLS verification setting with every request.

    `requests` lets the `REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE` environment variables override `Session.verify`
    unless the request sets `verify` itself, and pysnow never does. Without this, a CA file path or a disabled
    verification setting would be ignored on any worker where one of those variables is set.
    """

    def request(self, method, url, *args, **kwargs):
        """Send the request with `verify` set to the session's setting, unless the caller gave one."""
        if kwargs.get("verify") is None:
            kwargs["verify"] = self.verify
        return super().request(method, url, *args, **kwargs)


class ServiceNowSession(VerifyEachRequestMixin, requests.Session):
    """Session for basic and API key authentication."""


class ServiceNowOAuth2Session(VerifyEachRequestMixin, OAuth2Session):
    """OAuth2 session that gets a new access token from `token_url` whenever the current one expires.

    requests-oauthlib's own automatic refresh passes the arguments of the request being retried, such as
    pysnow's query parameters, into the body of the refresh request, so renewal is done here instead.
    """

    def __init__(self, client, client_secret):
        """Create the session; set `token_url` and call `fetch_access_token()` before sending requests."""
        super().__init__(client=client)
        self._client_secret = client_secret
        self.token_url = None

    def renew_access_token(self):
        """Replace the expired access token."""
        raise NotImplementedError

    def request(self, method, url, *args, **kwargs):  # pylint: disable=arguments-differ
        """Send the request, renewing the access token first if it has expired."""
        try:
            return super().request(method, url, *args, **kwargs)
        except TokenExpiredError:
            self.renew_access_token()
            return super().request(method, url, *args, **kwargs)


class PasswordGrantSession(ServiceNowOAuth2Session):
    """OAuth2 session for the password grant, which renews its access token with the refresh token."""

    def __init__(self, client_id, client_secret):
        """Create the session for the given OAuth client."""
        super().__init__(LegacyApplicationClient(client_id=client_id), client_secret)

    def fetch_access_token(self, username, password):
        """Request the first access token, and a refresh token, for `username`."""
        return self.fetch_token(
            self.token_url,
            username=username,
            password=password,
            client_id=self.client_id,
            client_secret=self._client_secret,
            include_client_id=True,
            timeout=TOKEN_REQUEST_TIMEOUT,
        )

    def renew_access_token(self):
        """Get a new access token with the refresh token."""
        self.refresh_token(
            self.token_url,
            client_id=self.client_id,
            client_secret=self._client_secret,
            timeout=TOKEN_REQUEST_TIMEOUT,
        )


class ClientCredentialsSession(ServiceNowOAuth2Session):
    """OAuth2 session for the client credentials grant, which fetches a new token when the current one expires.

    The client credentials grant issues no refresh token, so a sync that outlives the token needs a new one.
    """

    def __init__(self, client_id, client_secret):
        """Create the session for the given OAuth client."""
        super().__init__(BackendApplicationClient(client_id=client_id), client_secret)

    def fetch_access_token(self):
        """Request a new access token from `token_url`."""
        return self.fetch_token(
            self.token_url,
            client_id=self.client_id,
            client_secret=self._client_secret,
            include_client_id=True,
            timeout=TOKEN_REQUEST_TIMEOUT,
        )

    def renew_access_token(self):
        """Fetch a new access token, as there is no refresh token."""
        self.fetch_access_token()


class ServiceNowClient(Client):
    """Extend the pysnow Client with additional use-case-specific functionality."""

    def __init__(  # pylint: disable=too-many-arguments
        self,
        instance=None,
        username=None,
        password=None,
        worker=None,
        *,
        client_id=None,
        client_secret=None,
        api_key=None,
        verify=True,
    ):
        """Create a ServiceNowClient with the appropriate environment parameters.

        The authentication method is chosen from the credentials given; see `select_auth_method()`.

        Args:
            instance (str): Either a ServiceNow instance name, used as `<instance>.service-now.com`, or the full
                host name of an instance on another domain, such as `example.servicenowservices.com`.
            username (str): Username to authenticate with.
            password (str): Password to authenticate with.
            worker (Job): Job to log through, if any.
            client_id (str): OAuth client ID.
            client_secret (str): OAuth client secret.
            api_key (str): ServiceNow REST API key, sent in the `x-sn-apikey` header.
            verify (bool or str): TLS verification, as `requests` takes it: a boolean, or the path of a CA bundle.

        Raises:
            ServiceNowAuthenticationError: If the credentials are incomplete, or ServiceNow refuses to issue a token.
        """
        self.auth_method = select_auth_method(username, password, client_id, client_secret, api_key)
        if self.auth_method == AUTH_OAUTH_PASSWORD:
            session = PasswordGrantSession(client_id, client_secret)
        elif self.auth_method == AUTH_OAUTH_CLIENT_CREDENTIALS:
            session = ClientCredentialsSession(client_id, client_secret)
        else:
            session = ServiceNowSession()
            if self.auth_method == AUTH_API_KEY:
                session.headers[API_KEY_HEADER] = api_key
            else:
                session.auth = HTTPBasicAuth(username, password)
        session.verify = verify

        super().__init__(**self._connection_target(instance), session=session)

        self.worker = worker

        if self.auth_method == AUTH_OAUTH_PASSWORD:
            session.token_url = f"{self.base_url}/oauth_token.do"
            self._request_token(session.fetch_access_token, username, password)
        elif self.auth_method == AUTH_OAUTH_CLIENT_CREDENTIALS:
            session.token_url = f"{self.base_url}/oauth_token.do"
            self._request_token(session.fetch_access_token)

        # When getting records from ServiceNow, for reference fields, only return the sys_id value of the reference,
        # rather than returning a dict of {"link": "https://<instance>.service-now.com/...", "value": <sys_id>}
        # We don't need the link for our purposes, and including it makes it harder to preserve idempotence.
        self.parameters.exclude_reference_link = True

    def _request_token(self, fetch, *args, **kwargs):
        """Get the first OAuth access token, turning any failure into a `ServiceNowAuthenticationError`.

        Failing here, before anything is loaded, keeps a bad client secret from looking like an empty ServiceNow.
        """
        try:
            fetch(*args, **kwargs)
        except (OAuth2Error, requests.exceptions.RequestException) as exc:
            raise ServiceNowAuthenticationError(
                f"ServiceNow did not issue an OAuth access token from {self.base_url}/oauth_token.do: {exc}"
            ) from exc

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
