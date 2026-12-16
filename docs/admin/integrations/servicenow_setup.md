# ServiceNow Integration Setup

This guide will walk you through steps to set up ServiceNow integration with the `nautobot_ssot` app.

## Prerequisites

Before configuring the integration, please ensure, that `nautobot-ssot` app was [installed with ServiceNow integration extra dependencies](../install.md#install-guide).

```shell
pip install nautobot-ssot[servicenow]
```

## Configuration

Integration behavior can be controlled with the following settings:

- `instance`: The ServiceNow instance to connect to. Use the instance name for an instance at `<instance>.service-now.com`. For an instance on another domain, use its full host name, such as `example.servicenowservices.com`, with a port if it needs one (`example.servicenowservices.com:8443`).
- `username`: Username to access this instance
- `password`: Password to access this instance
- `client_id`: OAuth client ID, for [OAuth authentication](#authentication)
- `client_secret`: OAuth client secret, for [OAuth authentication](#authentication)
- `api_key`: REST API key, for [API key authentication](#authentication)

There is also the option of omitting these settings from `PLUGINS_CONFIG` and instead defining them through the UI at `/plugins/ssot/servicenow/config/` (reachable by navigating to **Apps > Installed Apps**, clicking the "gear" icon next to the *Single Source of Truth* entry, then clicking the *ServiceNow Configuration Instance* link) using Nautobot's standard UI and [secrets](https://nautobot.readthedocs.io/en/stable/core-functionality/secrets/) functionality.

> If you configure the integration's settings in `PLUGINS_CONFIG`, those values will take precedence over any configuration in the UI.

Depending on the amount of data involved, and the performance of your ServiceNow instance, you may need to increase the Nautobot job execution time limits ([`CELERY_TASK_SOFT_TIME_LIMIT`](https://nautobot.readthedocs.io/en/stable/configuration/optional-settings/#celery_task_soft_time_limit) and [`CELERY_TASK_TIME_LIMIT`](https://nautobot.readthedocs.io/en/stable/configuration/optional-settings/#celery_task_time_limit)) so that the job can execute to completion without timing out.

Below is an example snippet from `nautobot_config.py` that demonstrates how to enable and configure ServiceNow integration:

```python
PLUGINS_CONFIG = {
    "nautobot_ssot": {
        "enable_servicenow": True,
        "servicenow_instance": os.getenv("SERVICENOW_INSTANCE", ""),
        "servicenow_password": os.getenv("SERVICENOW_PASSWORD", ""),
        "servicenow_username": os.getenv("SERVICENOW_USERNAME", ""),
        "servicenow_client_id": os.getenv("SERVICENOW_CLIENT_ID", ""),
        "servicenow_client_secret": os.getenv("SERVICENOW_CLIENT_SECRET", ""),
        "servicenow_api_key": os.getenv("SERVICENOW_API_KEY", ""),
    }
}
```

!!! note
    All integration settings are defined in the block above as an example. Only some will be needed as described below.

## Authentication

The integration chooses how to sign in to ServiceNow from the credentials it finds. Provide only the credentials for the method you want:

| Method | Credentials | `PLUGINS_CONFIG` keys | Secrets Group secrets (access type **REST**) |
|---|---|---|---|
| API key | API key | `servicenow_api_key` | **Token** |
| OAuth, password grant | Client ID, client secret, username and password | `servicenow_client_id`, `servicenow_client_secret`, `servicenow_username`, `servicenow_password` | **Key** (client ID), **Secret** (client secret), **Username**, **Password** |
| OAuth, client credentials grant | Client ID and client secret | `servicenow_client_id`, `servicenow_client_secret` | **Key** (client ID), **Secret** (client secret) |
| Username and password | Username and password | `servicenow_username`, `servicenow_password` | **Username**, **Password** |

If credentials for more than one method are present, the first matching row in the table above is used. If `PLUGINS_CONFIG` sets any credential, the credentials come from `PLUGINS_CONFIG`, and the Secrets Group is only used for a username or password that `PLUGINS_CONFIG` leaves out. Otherwise all credentials come from the Secrets Group. The Job's details view shows which method the app configuration selects. Each Job run logs the method it uses, and logs a warning naming any credentials it ignores.

!!! warning
    If your credentials come from a Secrets Group, and that group also holds a REST **Token**, **Key** or **Secret** for another purpose, the integration switches to that method. Keep the ServiceNow credentials in a Secrets Group of their own.

### OAuth

Both grants get an access token from `https://<instance>/oauth_token.do`. In ServiceNow, create an OAuth API endpoint for external clients under **System OAuth > Application Registry** and use its client ID and client secret.

- **Password grant:** the token is issued for the given ServiceNow user. ServiceNow also issues a refresh token, which the integration uses to renew the access token during long syncs.
- **Client credentials grant:** no ServiceNow user password is needed. ServiceNow disables this grant by default. To enable it, an administrator must create the `glide.oauth.inbound.client.credential.grant_type.enabled` system property and set it to `true`. They must also set an **OAuth Application User** on the OAuth application, so that ServiceNow knows which user's roles apply. This grant issues no refresh token, so the integration requests a new access token whenever the current one expires.

See ServiceNow's [Client Credentials](https://docs.servicenow.com/bundle/xanadu-platform-security/page/integrate/authentication/concept/client-credentials.html) documentation for details.

If ServiceNow refuses to issue a token, the Job fails before it reads from or writes to ServiceNow, with ServiceNow's error in the Job log. If a secret exists in the Secrets Group but its value cannot be read, the Job also fails, rather than falling back to another method.

### API key

The API key is sent in the `x-sn-apikey` request header. In ServiceNow, this needs the **API Key and HMAC Authentication** plugin. It also needs an API key authentication profile that uses the `x-sn-apikey` header, a REST API Access Policy that applies the profile to the Table API, and a REST API key record for the user the integration acts as. See ServiceNow's [Configure API key](https://www.servicenow.com/docs/bundle/yokohama-platform-security/page/integrate/authentication/task/configure-api-key.html) documentation.

## Using an External Integration

Instead of the settings above, the **Nautobot ⟹ ServiceNow** Job can connect through a Nautobot [External Integration](https://docs.nautobot.com/projects/core/en/stable/user-guide/platform-functionality/externalintegration/). Select it in the Job's **External Integration** field. When one is selected:

- Its **Remote URL** is the ServiceNow instance, such as `https://example.servicenowservices.com`.
- The credentials come from its **Secrets Group**, using the secret types in the [Authentication](#authentication) table.
- **Verify SSL** and **CA File Path** control TLS certificate verification. They apply even when the `REQUESTS_CA_BUNDLE` or `CURL_CA_BUNDLE` environment variable is set.

The External Integration's timeout, HTTP method, headers and extra config are not used. When the field is left empty, the Job uses the `PLUGINS_CONFIG` settings and the ServiceNow configuration page, as before. Using several External Integrations lets one Nautobot sync to more than one ServiceNow instance.

## Duplicates

When duplicates records are encountered in ServiceNow this is problematic for Nautobot to identify the correct record to update. The ServiceNow SSOT sync logic will warn you about these duplicate instances but it is up to the end-user to reconcile them for accurate data syncronization.

At the end of an SSOT run, for every ServiceNow table where duplicates were found - a corresponding `duplicate_${table}.txt` file will be present in the results. This is in the format of a CSV file with the top row containing the attribute name and each subsequent row being the element that was found in duplicate.

For example, if multiple product models were discovered you'll see a log warning and a file called `duplicate_product_model.txt` in the SSOT run output with contents such as:

```
manufacturer_name,model_name,model_number
Cisco,Catalyst 9300,C9300-48P
Dell,PowerEdge R740,R740-8SFF
HP,ProLiant DL360,DL360-G10
Juniper,EX4300,EX4300-48P
Arista,7050X3,DCS-7050X3-32S
```

## Upgrading from `nautobot-plugin-ssot-servicenow` App

!!! warning
    When upgrading from `nautobot-plugin-ssot-servicenow` app, it's necessary to [avoid conflicts](../upgrade.md#potential-apps-conflicts).

- Uninstall the old app:
    ```shell
    pip uninstall nautobot-plugin-ssot-servicenow
    ```
- Upgrade the app with required extras:
    ```shell
    pip install --upgrade nautobot-ssot[servicenow]
    ```
- Fix `nautobot_config.py` by removing `nautobot_ssot_servicenow` from `PLUGINS` and merging app configuration into `nautobot_ssot`:
    ```python
    PLUGINS = [
        "nautobot_ssot",
        # "servicenow"  # REMOVE THIS LINE
    ]

    PLUGINS_CONFIG = {
        # "nautobot_ssot_servicenow": {  REMOVE THIS APP CONFIGURATION
        #      MOVE CONFIGURATION TO `nautobot_ssot` SECTION AND UPDATE KEYS
        #     "instance": os.getenv("SERVICENOW_INSTANCE"),
        #     "username": os.getenv("SERVICENOW_USERNAME"),
        #     "password": os.getenv("SERVICENOW_PASSWORD"),
        # }
        "nautobot_ssot": {
            # Enable ServiceNow integration
            "enable_servicenow": True,
            # Following lines are moved from `nautobot_ssot_servicenow` and prefixed with `servicenow_`
            "servicenow_instance": "",
            "servicenow_password": "",
            "servicenow_username": "",
        }
    }
    ```

!!! note
    Configuration keys are prefixed with `servicenow_`.

