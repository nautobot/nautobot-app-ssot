"""Unit tests for Infoblox client."""

# pylint: disable=protected-access,too-many-lines
# pylint: disable=too-many-public-methods
import unittest
from collections import namedtuple
from os import path
from unittest.mock import patch

import requests_mock
from requests.exceptions import JSONDecodeError
from requests.models import HTTPError

from nautobot_ssot.integrations.infoblox.utils.client import InvalidUrlScheme, get_default_ext_attrs, get_dns_name

from .fixtures_infoblox import (
    LOCALHOST,
    create_a_record,
    create_host_record,
    create_ptr_record,
    find_network_reference,
    find_next_available_ip,
    get_a_record_by_ip,
    get_a_record_by_name,
    get_all_dns_views,
    get_all_ipv4address_networks,
    get_all_ipv4address_networks_bulk,
    get_all_ipv4address_networks_large,
    get_all_ipv4address_networks_medium,
    get_all_network_views,
    get_all_ranges,
    get_all_records_by_type,
    get_all_subnets_page_1,
    get_all_subnets_page_2,
    get_authoritative_zone,
    get_authoritative_zones_for_dns_view,
    get_dhcp_lease_from_hostname,
    get_dhcp_lease_from_ipv4,
    get_host_by_ip,
    get_host_record_by_name,
    get_network_containers,
    get_network_containers_ipv6,
    get_network_view,
    get_ptr_record_by_ip,
    get_ptr_record_by_name,
    localhost_client_infoblox,
    search_ipv4_address,
)

Origin = namedtuple("Origin", ["name", "slug"])

# Setup Mock information
HERE = path.abspath(path.dirname(__file__))

API_CALLS = [
    {
        "url": "https://mocktower/api/v2/inventories/",
        "fixture": f"{HERE}/fixtures/get_all_ipv4_address_networks.json",
        "method": "get",
    },
]

SLACK_ORIGIN = Origin(name="Slack", slug="slack")


class TestInfobloxTest(unittest.TestCase):
    """Test Version is the same."""

    def setUp(self) -> None:
        self.infoblox_client = localhost_client_infoblox(LOCALHOST)

    def test_urlparse_without_protocol(self):
        """Test urlparse returns HTTPS when only URL sent."""
        infoblox_client = localhost_client_infoblox("mock_url.com")
        self.assertEqual(infoblox_client.url, "https://mock_url.com")

    def test_urlparse_with_http_protocol(self):
        """Test urlparse returns HTTPS when HTTP protocol sent."""
        infoblox_client = localhost_client_infoblox("http://mock_url.com")
        self.assertEqual(infoblox_client.url, "https://mock_url.com")

    def test_urlparse_with_https_protocol(self):
        """Test urlparse returns HTTPS when HTTPS protocol sent."""
        infoblox_client = localhost_client_infoblox("https://mock_url.com")
        self.assertEqual(infoblox_client.url, "https://mock_url.com")

    def test_urlparse_with_file_protocol(self):
        """Test urlparse returns HTTPS when file link sent."""
        with self.assertRaises(InvalidUrlScheme):
            localhost_client_infoblox("file://mock_file.txt")
        self.assertLogs("Invalid URL scheme 'file' found for Infoblox URL. Please correct to use HTTPS.")

    def test_get_dns_name(self):
        """Test that get_dns_name method returns what we expect."""
        tests = {
            "www.test.com": "www.test.com",
            "ServerName (Dev)": "ServerName_Dev",
            "Test Printer": "Test_Printer",
            "(TEST)": "",
        }
        for fqdn, expected in tests.items():
            results = get_dns_name(possible_fqdn=fqdn)
            self.assertEqual(results, expected)

    def test_get_default_ext_attrs_honors_exclusions(self):
        """Excluded attributes get no default placeholder, whether listed by Infoblox name or custom field key."""
        review_list = [{"extattrs": {"Site Code": {"value": "HQ"}, "Owner": {"value": "netops"}}}, {"extattrs": {}}]
        for excluded in (["Site Code"], ["site_code"]):
            with self.subTest(excluded=excluded):
                self.assertEqual(get_default_ext_attrs(review_list, excluded_attrs=excluded), {"owner": None})
        self.assertEqual(get_default_ext_attrs(review_list), {"site_code": None, "owner": None})

    def test_request_success_generic(self):
        """Test generic _request with OK status."""
        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/test_url")
            resp = self.infoblox_client._request("GET", "test_url")
        self.assertEqual(resp.status_code, 200)

    def test_request_error_is_raised_with_api_message_and_not_logged(self):
        """An API error is reported once, through the raised exception, not also logged by the client."""
        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/test_url", json={"text": "Bad Request detail"}, status_code=400)
            with self.assertNoLogs("nautobot.ssot.infoblox", level="ERROR"):
                with self.assertRaises(HTTPError) as ctx:
                    self.infoblox_client._request("GET", "test_url")
        self.assertIn("Bad Request detail", str(ctx.exception))

    def test_request_with_headers(self):
        """Test request header contents."""

        def check_headers(request):
            """Check all header fields except authentication"""
            unittest.TestCase.assertEqual(unittest.TestCase(), request.headers["Accept-Encoding"], "gzip, deflate")
            unittest.TestCase.assertEqual(unittest.TestCase(), request.headers["Accept"], "*/*")
            unittest.TestCase.assertEqual(unittest.TestCase(), request.headers["Connection"], "keep-alive")
            unittest.TestCase.assertEqual(unittest.TestCase(), request.headers["Content-type"], "application/json")

            return True

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/test_url", additional_matcher=check_headers)
            resp = self.infoblox_client._request("GET", "test_url")
        self.assertEqual(resp.status_code, 200)

    def test_get_all_ipv4_address_networks_success(self):
        """Test get_all_ipv4_address_networks success."""
        mock_prefix = "10.220.0.100/31"
        mock_response = get_all_ipv4address_networks()
        mock_uri = "request"

        with requests_mock.Mocker() as req:
            req.post(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_all_ipv4address_networks(prefixes=[(mock_prefix, "default")])

        self.assertEqual(resp, mock_response[0])

    def test_get_all_ipv4_address_networks_failure_raises(self):
        """Test get_all_ipv4_address_networks raises on an HTTP error or a non-JSON body, for batched and paged requests."""
        # A /31 is fetched in a batched POST; a prefix over 1000 hosts is fetched with a paged GET.
        for mock_prefix, method, mock_uri in (
            ("10.220.0.100/31", "POST", "request"),
            ("10.0.0.0/16", "GET", "ipv4address"),
        ):
            for response, error in (
                ({"json": "", "status_code": 404}, HTTPError),
                ({"text": "<html>"}, JSONDecodeError),
            ):
                with self.subTest(prefix=mock_prefix, error=error.__name__), requests_mock.Mocker() as req:
                    req.register_uri(method, f"{LOCALHOST}/{mock_uri}", **response)
                    with self.assertRaises(error):
                        self.infoblox_client.get_all_ipv4address_networks([(mock_prefix, "default")])

    def test_get_all_ipv4_address_networks_later_failure_raises(self):
        """Test get_all_ipv4_address_networks raises when a later page or a later batch fails."""
        first_page = {"json": {"result": [], "next_page_id": "page2"}}
        with self.subTest("later page"), requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/ipv4address", [first_page, {"json": "", "status_code": 500}])
            with self.assertRaises(HTTPError):
                self.infoblox_client.get_all_ipv4address_networks([("10.0.0.0/16", "default")])
        # Two /23s (512 hosts each) don't fit in one 1000-host batch, so they are sent in two POSTs.
        with self.subTest("later batch"), requests_mock.Mocker() as req:
            req.post(f"{LOCALHOST}/request", [{"json": [[]]}, {"json": "", "status_code": 500}])
            with self.assertRaises(HTTPError):
                self.infoblox_client.get_all_ipv4address_networks(
                    [("10.1.0.0/23", "default"), ("10.2.0.0/23", "default")]
                )

    def test_get_all_ipv4_address_networks_medium_data_success(self):
        """Test get_all_ipv4_address_networks success with medium data set."""
        prefixes = [("172.16.0.0/29", "default"), ("10.220.0.100/31", "default")]
        mock_uri = "request"
        response = [get_all_ipv4address_networks_medium()[0] + get_all_ipv4address_networks()[0]]
        with requests_mock.Mocker() as req:
            req.post(
                f"{LOCALHOST}/{mock_uri}",
                json=response,
                status_code=201,
            )
            resp = self.infoblox_client.get_all_ipv4address_networks(prefixes=prefixes)
        expected = get_all_ipv4address_networks_medium()[0] + get_all_ipv4address_networks()[0]
        self.assertEqual(resp, expected)

    def test_get_all_ipv4_address_networks_large_data_success(self):
        """Test get_all_ipv4_address_networks success with large data set.

        A prefix larger than 1000 hosts is fetched via a paged GET on the 'ipv4address'
        endpoint, while smaller prefixes are still batched through the 'request' endpoint.
        """
        prefixes = [("10.0.0.0/22", "default"), ("10.220.0.100/31", "default")]

        with requests_mock.Mocker() as req:
            # /22 (> 1000 hosts) is paged directly from the ipv4address endpoint
            req.get(
                f"{LOCALHOST}/ipv4address",
                json={"result": get_all_ipv4address_networks_large()[0]},
                status_code=200,
            )
            # /31 (<= 1000 hosts) is batched through the request endpoint
            req.post(
                f"{LOCALHOST}/request",
                json=get_all_ipv4address_networks(),
                status_code=201,
            )
            resp = self.infoblox_client.get_all_ipv4address_networks(prefixes=prefixes)

        expected = get_all_ipv4address_networks_large()[0] + get_all_ipv4address_networks()[0]
        self.assertEqual(resp, expected)

    def test_get_all_ipv4_address_networks_large_prefix_pages(self):
        """Test that a single large prefix is fetched across multiple pages via the ipv4address endpoint."""
        prefixes = [("10.0.0.0/22", "default")]
        page_one = {
            "result": [
                {
                    "ip_address": "10.0.0.1",
                    "network": "10.0.0.0/22",
                    "network_view": "default",
                    "objects": [],
                    "status": "USED",
                    "types": [],
                    "usage": [],
                    "mac_address": "",
                    "names": [],
                },
            ],
            "next_page_id": "page-2",
        }
        page_two = {
            "result": [
                {
                    "ip_address": "10.0.0.2",
                    "network": "10.0.0.0/22",
                    "network_view": "default",
                    "objects": [],
                    "status": "USED",
                    "types": [],
                    "usage": [],
                    "mac_address": "",
                    "names": [],
                },
            ],
        }
        with requests_mock.Mocker() as req:
            req.get(
                f"{LOCALHOST}/ipv4address",
                [
                    {"json": page_one, "status_code": 200},
                    {"json": page_two, "status_code": 200},
                ],
            )
            resp = self.infoblox_client.get_all_ipv4address_networks(prefixes=prefixes)
        self.assertEqual(resp, page_one["result"] + page_two["result"])

    def test_get_all_ipv4_address_networks_bulk_data_success(self):
        """Test get_all_ipv4_address_networks success with a bulk data set that exceeds 1k results."""
        prefixes = [("192.168.0.0/23", "default"), ("192.168.2.0/23", "default")]
        mock_uri = "request"
        with requests_mock.Mocker() as req:
            req.post(
                f"{LOCALHOST}/{mock_uri}",
                [
                    {"json": get_all_ipv4address_networks_bulk(), "status_code": 201},
                    {"json": [], "status_code": 201},
                ],
            )
            resp = self.infoblox_client.get_all_ipv4address_networks(prefixes=prefixes)
        self.assertEqual(resp, get_all_ipv4address_networks_bulk()[0])

    def test_get_all_records_by_type_paged_success(self):
        """Test get_all_records_by_type aggregates paged results keyed by '_ref'."""
        mock_uri = "record:a"
        page_one = {
            "result": [
                {"_ref": "record:a/abc:host1.test/default", "name": "host1.test", "ipv4addr": "10.0.0.1"},
            ],
            "next_page_id": "page-2",
        }
        page_two = {
            "result": [
                {"_ref": "record:a/def:host2.test/default", "name": "host2.test", "ipv4addr": "10.0.0.2"},
            ],
        }
        with requests_mock.Mocker() as req:
            req.get(
                f"{LOCALHOST}/{mock_uri}",
                [
                    {"json": page_one, "status_code": 200},
                    {"json": page_two, "status_code": 200},
                ],
            )
            resp = self.infoblox_client.get_all_records_by_type("record:a", "name,ipv4addr")

        self.assertEqual(
            resp,
            {
                "record:a/abc:host1.test/default": {
                    "_ref": "record:a/abc:host1.test/default",
                    "name": "host1.test",
                    "ipv4addr": "10.0.0.1",
                },
                "record:a/def:host2.test/default": {
                    "_ref": "record:a/def:host2.test/default",
                    "name": "host2.test",
                    "ipv4addr": "10.0.0.2",
                },
            },
        )

    def test_get_all_records_by_type_failure_raises(self):
        """Test get_all_records_by_type raises on an HTTP error or a non-JSON body, on any page."""
        first_page = {"json": {"result": [], "next_page_id": "page2"}}
        for name, responses, error in (
            ("first page HTTP error", [{"json": "", "status_code": 404}], HTTPError),
            ("first page not JSON", [{"text": "<html>"}], JSONDecodeError),
            ("later page HTTP error", [first_page, {"json": "", "status_code": 500}], HTTPError),
        ):
            with self.subTest(name), requests_mock.Mocker() as req:
                req.get(f"{LOCALHOST}/record:a", responses)
                with self.assertRaises(error):
                    self.infoblox_client.get_all_records_by_type("record:a", "name,ipv4addr")

    def test_get_all_records_by_type_aggregates_records(self):
        """Test get_all_records_by_type keys realistic records by '_ref' for each WAPI object type."""
        responses_by_type = get_all_records_by_type()

        for record_type, mock_response in responses_by_type.items():
            with self.subTest(record_type=record_type):
                with requests_mock.Mocker() as req:
                    req.get(f"{LOCALHOST}/{record_type}", json=mock_response, status_code=200)
                    resp = self.infoblox_client.get_all_records_by_type(record_type, "name,ipv4addr")

                expected = {record["_ref"]: record for record in mock_response["result"]}
                self.assertEqual(resp, expected)

    def test_get_host_record_by_name_success(self):
        """Test get_host_by_record success."""
        mock_fqdn = "test.fqdn.com"
        mock_response = get_host_record_by_name()
        mock_uri = "record:host"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_host_record_by_name(mock_fqdn)

        self.assertEqual(resp, mock_response["result"])

    def test_get_host_record_by_name_fail(self):
        """Test get_host_by_record success."""
        mock_fqdn = "test.fqdn.com"
        mock_response = ""
        mock_uri = "record:host"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=404)
            with self.assertRaises(HTTPError) as context:
                self.infoblox_client.get_host_record_by_name(mock_fqdn)

        self.assertEqual(context.exception.response.status_code, 404)

    def test_get_host_record_by_ip_success(self):
        """Test get_host_by_ip success."""
        mock_ip = "10.10.0.2"
        mock_response = get_host_by_ip()
        mock_uri = "record:host"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_host_record_by_ip(mock_ip)

        self.assertEqual(resp, mock_response["result"])

    def test_get_host_record_by_ip_fail(self):
        """Test get_host_by_ip fail."""
        mock_ip = "10.10.0.2"
        mock_response = ""
        mock_uri = "record:host"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=404)
            with self.assertRaises(HTTPError) as context:
                self.infoblox_client.get_host_record_by_ip(mock_ip)

        self.assertEqual(context.exception.response.status_code, 404)

    def test_get_a_record_by_name_success(self):
        """Test get_a_record_by_name success."""
        mock_fqdn = "test.fqdn.com"
        mock_response = get_a_record_by_name()
        mock_uri = "record:a"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_a_record_by_name(mock_fqdn)

        self.assertEqual(resp, mock_response["result"])

    def test_get_a_record_by_name_fail(self):
        """Test get_a_record_by_name fail."""
        mock_fqdn = "test.fqdn.com"
        mock_response = ""
        mock_uri = "record:a"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=404)
            with self.assertRaises(HTTPError) as context:
                self.infoblox_client.get_a_record_by_name(mock_fqdn)

        self.assertEqual(context.exception.response.status_code, 404)

    def test_get_a_record_by_ip_success(self):
        """Test get_a_record_by_ip success."""
        mock_ip = "10.10.0.2"
        mock_response = get_a_record_by_ip()
        mock_uri = "record:a"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_a_record_by_ip(mock_ip)

        self.assertEqual(resp, mock_response["result"][0])

    def test_get_a_record_by_ip_fail(self):
        """Test get_a_record_by_ip fail."""
        mock_ip = "10.10.0.2"
        mock_response = ""
        mock_uri = "record:a"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=404)
            with self.assertRaises(HTTPError) as context:
                self.infoblox_client.get_a_record_by_ip(mock_ip)

        self.assertEqual(context.exception.response.status_code, 404)

    def test_get_all_dns_views_success(self):
        """Test get_all_dns_views success."""
        mock_response = get_all_dns_views()
        mock_uri = "view"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_all_dns_views()

        self.assertEqual(resp, mock_response["result"])

    def test_get_all_dns_views_fail(self):
        """Test get_all_dns_views fail."""
        mock_response = ""
        mock_uri = "view"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=404)
            with self.assertRaises(HTTPError) as context:
                self.infoblox_client.get_all_dns_views()

        self.assertEqual(context.exception.response.status_code, 404)

    def test_get_dhcp_lease_from_ipv4_success(self):
        """Test get_dhcp_lease_from_ipv4 success."""
        mock_ip = "10.10.0.2"
        mock_response = get_dhcp_lease_from_ipv4()
        mock_uri = "lease"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_dhcp_lease_from_ipv4(mock_ip)

        self.assertEqual(resp, mock_response)

    def test_get_dhcp_lease_from_ipv4_fail(self):
        """Test get_dhcp_lease_from_ipv4 fail."""
        mock_ip = "10.10.0.2"
        mock_response = ""
        mock_uri = "lease"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=404)
            with self.assertRaises(HTTPError) as context:
                self.infoblox_client.get_dhcp_lease_from_ipv4(mock_ip)

        self.assertEqual(context.exception.response.status_code, 404)

    def test_get_dhcp_lease_from_hostname_success(self):
        """Test get_dhcp_lease_from_hostname success."""
        mock_host = "testdevice1.test"
        mock_response = get_dhcp_lease_from_hostname()
        mock_uri = "lease"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_dhcp_lease_from_hostname(mock_host)

        self.assertEqual(resp, mock_response)

    def test_get_dhcp_lease_from_hostname_fail(self):
        """Test get_dhcp_lease_from_hostname fail."""
        mock_host = "testdevice1.test"
        mock_response = ""
        mock_uri = "lease"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=404)
            with self.assertRaises(HTTPError) as context:
                self.infoblox_client.get_dhcp_lease_from_hostname(mock_host)

        self.assertEqual(context.exception.response.status_code, 404)

    def test_get_all_ranges_success(self):
        """Test get_all_ranges success."""
        mock_response = get_all_ranges()
        mock_uri = "range"
        expected = {
            "default": {
                "10.10.0.0/23": ["10.10.0.20-10.0.0.255", "10.10.1.20-10.10.1.254"],
                "10.220.64.0/21": ["10.220.65.200-10.220.65.255"],
            },
            "non-default-view": {"192.168.1.0/24": ["192.168.1.50-192.168.1.254"]},
        }

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_all_ranges()

        self.assertEqual(resp, expected)

    def test_get_all_ranges_fail(self):
        """Test get_all_ranges fail."""
        mock_response = ""
        mock_uri = "range"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=404)
            response = self.infoblox_client.get_all_ranges()

        self.assertEqual(response, {})

    def test_get_all_subnets_success(self):
        """Test get_all_subnets success."""
        mock_subnets_response_page_1 = get_all_subnets_page_1()
        mock_subnets_response_page_2 = get_all_subnets_page_2()
        mock_uri = "network"
        mock_range_response = get_all_ranges()

        expected = [result.copy() for result in mock_subnets_response_page_1.get("result")] + [
            result.copy() for result in mock_subnets_response_page_2.get("result")
        ]
        expected[1]["ranges"] = ["10.220.65.200-10.220.65.255"]

        with requests_mock.Mocker() as req:
            req.register_uri("GET", "/_page_id=123456789")
            req.get(
                f"{LOCALHOST}/{mock_uri}?_paging=1&_return_as_object=1&_return_fields=network,network_view,comment,extattrs,rir_organization,rir,vlans&_max_results=10000",
                json=mock_subnets_response_page_1,
                status_code=200,
            )
            req.get(
                f"{LOCALHOST}/{mock_uri}?_paging=1&_return_as_object=1&_return_fields=network,network_view,comment,extattrs,rir_organization,rir,vlans&_max_results=10000&_page_id=123456789",
                json=mock_subnets_response_page_2,
                status_code=200,
            )
            req.get(f"{LOCALHOST}/range", json=mock_range_response, status_code=200)
            with self.assertNoLogs("nautobot.ssot.infoblox", level="INFO"):
                resp = self.infoblox_client.get_all_subnets()

        self.assertEqual(resp, expected)

    def test_get_all_subnets_ipv6_skips_range_lookup(self):
        """IPv6 subnets are read from `ipv6network`, with no DHCP Range lookup and no INFO-level log."""
        mock_response = {"result": [{"network": "2001:db8::/64", "network_view": "default"}]}
        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/ipv6network", json=mock_response, status_code=200)
            with self.assertNoLogs("nautobot.ssot.infoblox", level="INFO"):
                resp = self.infoblox_client.get_all_subnets(ipv6=True)
            requested = [request.path.rsplit("/", 1)[-1] for request in req.request_history]

        self.assertEqual(resp, mock_response["result"])
        self.assertEqual(requested, ["ipv6network"])

    def test_get_all_subnets_fail(self):
        """Test get_all_subnets fail."""
        mock_response = ""
        mock_uri = "network"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=404)
            response = self.infoblox_client.get_all_subnets()

        self.assertEqual(response, [])

    def test_get_all_subnets_fail_raise_on_error(self):
        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/network", json="", status_code=500)
            with self.assertRaises(HTTPError):
                self.infoblox_client.get_all_subnets(prefix="10.0.0.0/8", raise_on_error=True)

    def test_get_all_subnets_non_json_raise_on_error(self):
        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/network", text="<html>Service Unavailable</html>", status_code=200)
            self.assertEqual(self.infoblox_client.get_all_subnets(), "<html>Service Unavailable</html>")
            with self.assertRaises(ValueError):
                self.infoblox_client.get_all_subnets(raise_on_error=True)

    def test_get_child_subnets_from_container_non_json_raise_on_error(self):
        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/network", text="<html>Service Unavailable</html>", status_code=200)
            with self.assertRaises(ValueError):
                self.infoblox_client.get_child_subnets_from_container(prefix="10.0.0.0/8", raise_on_error=True)

    def test_get_child_subnets_from_container_follows_next_page_id(self):
        page_1 = {"result": [{"network": "10.0.0.0/24"}], "next_page_id": "page-2"}
        page_2 = {"result": [{"network": "10.0.1.0/24"}]}
        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/network", [{"json": page_1}, {"json": page_2}])
            resp = self.infoblox_client.get_child_subnets_from_container(prefix="10.0.0.0/8", raise_on_error=True)
            queries = [request.qs for request in req.request_history]

        self.assertEqual(resp, page_1["result"] + page_2["result"])
        self.assertEqual(queries[0]["_paging"], ["1"])
        self.assertNotIn("_page_id", queries[0])
        self.assertEqual(queries[1]["_page_id"], ["page-2"])

    def test_get_network_containers_follows_next_page_id(self):
        page_1 = {"result": [{"network": "10.0.0.0/16"}], "next_page_id": "page-2"}
        page_2 = {"result": [{"network": "10.1.0.0/16"}]}
        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/networkcontainer", [{"json": page_1}, {"json": page_2}])
            resp = self.infoblox_client.get_network_containers(network_view="default")

        self.assertEqual(
            resp,
            [{"network": "10.0.0.0/16", "status": "container"}, {"network": "10.1.0.0/16", "status": "container"}],
        )

    def test_get_child_network_containers_follows_next_page_id(self):
        page_1 = {"result": [{"network": "10.0.0.0/16"}], "next_page_id": "page-2"}
        page_2 = {"result": [{"network": "10.1.0.0/16"}]}
        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/networkcontainer", [{"json": page_1}, {"json": page_2}])
            resp = self.infoblox_client.get_child_network_containers(prefix="10.0.0.0/8")

        self.assertEqual([record["network"] for record in resp], ["10.0.0.0/16", "10.1.0.0/16"])

    def test_get_network_containers_empty_body_raise_on_error(self):
        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/networkcontainer", text="", status_code=200)
            self.assertEqual(self.infoblox_client.get_network_containers(), "")
            with self.assertRaises(ValueError):
                self.infoblox_client.get_network_containers(raise_on_error=True)

    def test_get_tree_from_container_non_json_child_response_raises(self):
        root = {"result": [{"network": "10.0.0.0/8", "network_view": "default"}]}
        with requests_mock.Mocker() as req:
            req.get(
                f"{LOCALHOST}/networkcontainer",
                [{"json": root}, {"text": "<html>Bad Gateway</html>", "status_code": 200}],
            )
            with self.assertRaises(ValueError):
                self.infoblox_client.get_tree_from_container(
                    root_container="10.0.0.0/8", network_view="default", raise_on_error=True
                )

    def test_get_child_subnets_from_container_fail(self):
        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/network", json="", status_code=500)
            self.assertEqual(self.infoblox_client.get_child_subnets_from_container(prefix="10.0.0.0/8"), [])
            with self.assertRaises(HTTPError):
                self.infoblox_client.get_child_subnets_from_container(prefix="10.0.0.0/8", raise_on_error=True)

    def test_get_authoritative_zone_success(self):
        """Test get_authoritative_zone success."""
        mock_response = get_authoritative_zone()
        mock_uri = "zone_auth"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_authoritative_zone()

        self.assertEqual(resp, mock_response["result"])

    def test_get_authoritative_zone_fail(self):
        """Test get_authoritative_zone fail."""
        mock_response = ""
        mock_uri = "zone_auth"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=404)
            with self.assertRaises(HTTPError) as context:
                self.infoblox_client.get_authoritative_zone()

        self.assertEqual(context.exception.response.status_code, 404)

    def test_create_ptr_record_success(self):
        mock_uri = "record:ptr"
        mock_fqdn = "test-device.test-site"
        mock_ip_address = "10.1.1.1"

        mock_response = create_ptr_record()
        with requests_mock.Mocker() as req:
            req.post(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)

            resp = self.infoblox_client.create_ptr_record(mock_fqdn, mock_ip_address)
        self.assertEqual(resp, mock_response["result"])

    def test_create_ptr_record_failure(self):
        mock_uri = "record:ptr"
        mock_fqdn = "test-device.test-site"
        mock_ip_address = "10.1.1.1"
        mock_reverse_host = "wrong_reverse_dns"
        mock_payload = {"name": mock_reverse_host, "ptrdname": mock_fqdn, "ipv4addr": mock_ip_address}

        with requests_mock.Mocker() as req:
            req.post(f"{LOCALHOST}/{mock_uri}", json=mock_payload, status_code=404)

            with self.assertRaises(HTTPError) as context:
                self.infoblox_client.create_ptr_record(mock_fqdn, mock_ip_address)

        self.assertEqual(context.exception.response.status_code, 404)

    def test_create_a_record_success(self):
        mock_uri = "record:a"
        mock_fqdn = "test-device.test-site"
        mock_ip_address = "10.1.1.1"

        mock_response = create_a_record()
        with requests_mock.Mocker() as req:
            req.post(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)

            resp = self.infoblox_client.create_a_record(mock_fqdn, mock_ip_address)

        self.assertEqual(resp, mock_response["result"])

    def test_create_a_record_failure(self):
        mock_uri = "record:a"
        mock_fqdn = "test-device.test-site"
        mock_ip_address = "10.1.1.1"

        with requests_mock.Mocker() as req:
            req.post(f"{LOCALHOST}/{mock_uri}", json="", status_code=404)

            with self.assertRaises(HTTPError) as context:
                self.infoblox_client.create_a_record(mock_fqdn, mock_ip_address)

        self.assertEqual(context.exception.response.status_code, 404)

    def test_create_host_record_success(self):
        mock_uri = "record:host"
        mock_fqdn = "test-device.test-site"
        mock_ip_address = "10.1.1.1"

        mock_response = create_host_record()
        with requests_mock.Mocker() as req:
            req.post(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)

            resp = self.infoblox_client.create_host_record(mock_fqdn, mock_ip_address)

        self.assertEqual(resp, mock_response["result"])

    def test_create_host_record_failure(self):
        mock_uri = "record:host"
        mock_fqdn = "test-device.test-site"
        mock_ip_address = "10.1.1.1"

        with requests_mock.Mocker() as req:
            req.post(f"{LOCALHOST}/{mock_uri}", json="", status_code=404)
            response = self.infoblox_client.create_host_record(mock_fqdn, mock_ip_address)

        self.assertEqual(response, [])

    def test_create_range_success(self):
        params = {"network": "10.0.0.0/24", "start_addr": "10.0.0.200", "end_addr": "10.0.0.254"}
        with patch.object(self.infoblox_client, "_request") as mock_request_function:
            self.infoblox_client.create_range("10.0.0.0/24", "10.0.0.200", "10.0.0.254")
        mock_request_function.assert_called_with("POST", "range", params=params)

    @patch("nautobot_ssot.integrations.infoblox.utils.client.InfobloxApi._find_network_reference")
    def test_find_next_available_ip_success(self, mock_find_network_reference):
        test_network = "10.220.0.0/22"
        mock_find_network_reference.return_value = find_network_reference().get("result")
        mock_uri = "network/ZG5zLm5ldHdvcmskMTAuMjIwLjAuMC8yMi8w:10.220.0.0/22/default"

        mock_response = find_next_available_ip()
        with requests_mock.Mocker() as req:
            req.post(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)

            next_ip = self.infoblox_client.find_next_available_ip(test_network)

        self.assertEqual(next_ip, "10.220.0.1")

    @patch("nautobot_ssot.integrations.infoblox.utils.client.InfobloxApi._find_network_reference")
    def test_find_next_available_ip_no_network_reference(self, mock_find_network_reference):
        test_network = "10.220.0.0/22"
        mock_find_network_reference.side_effect = Exception
        mock_uri = ""

        mock_response = ""
        with requests_mock.Mocker() as req:
            req.post(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)

            next_ip = self.infoblox_client.find_next_available_ip(test_network)

        self.assertEqual(next_ip, "")

    @patch("nautobot_ssot.integrations.infoblox.utils.client.InfobloxApi.find_next_available_ip")
    def test_reserve_fixed_address_success(self, mock_find_next_available_ip):
        test_network = "10.220.0.0/22"
        test_mac = "11:22:33:AA:BB:CC"
        mock_find_next_available_ip.return_value = "10.220.0.1"
        mock_uri = "fixedaddress"

        mock_response = {"result": {"ipv4addr": "10.220.0.1"}}
        with requests_mock.Mocker() as req:
            req.post(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)

            reserved_ip = self.infoblox_client.reserve_fixed_address(test_network, test_mac)

        self.assertEqual(reserved_ip, "10.220.0.1")

    @patch("nautobot_ssot.integrations.infoblox.utils.client.InfobloxApi.find_next_available_ip")
    def test_reserve_fixed_address_no_ip(self, mock_find_next_available_ip):
        test_network = "10.220.0.0/22"
        test_mac = "11:22:33:AA:BB:CC"
        mock_find_next_available_ip.return_value = ""
        mock_uri = "fixedaddress"

        mock_response = ""
        with requests_mock.Mocker() as req:
            req.post(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)

            reserved_ip = self.infoblox_client.reserve_fixed_address(test_network, test_mac)

        self.assertFalse(reserved_ip)

    def test_find_network_reference_success(self):
        """Test find network reference success."""
        mock_uri = "network"
        mock_network = "10.220.0.0/22"

        mock_response = find_network_reference()
        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)

            resp = self.infoblox_client._find_network_reference(mock_network)

        self.assertEqual(resp["result"], mock_response["result"])

    def test_find_network_reference_none(self):
        """Test find network reference none found."""
        mock_uri = "network"
        mock_network = "10.220.0.0/22"

        mock_response = {"result": []}
        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)

            resp = self.infoblox_client._find_network_reference(mock_network)

        self.assertEqual(resp["result"], mock_response["result"])

    def test_find_network_reference_failure(self):
        """Test find network reference failure."""
        mock_uri = "network"
        mock_network = "10.220.0.0/22"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json="", status_code=404)

            with self.assertRaises(HTTPError) as context:
                self.infoblox_client._find_network_reference(mock_network)

        self.assertEqual(context.exception.response.status_code, 404)

    def test_get_ptr_record_by_name_success(self):
        """Test get_ptr_record_by_name success."""
        mock_fqdn = "testdevice1.test"
        mock_response = get_ptr_record_by_name()
        mock_uri = "record:ptr"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_ptr_record_by_name(mock_fqdn)

        self.assertEqual(resp, mock_response["result"])

    def test_get_ptr_record_by_name_none(self):
        """Test get_ptr_record_by_name none found."""
        mock_fqdn = "testdevice1.test"
        mock_response = {"result": []}
        mock_uri = "record:ptr"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_ptr_record_by_name(mock_fqdn)

        self.assertEqual(resp, mock_response["result"])

    def test_get_ptr_record_by_name_fail(self):
        """Test get_ptr_record_by_name fail."""
        mock_fqdn = "testdevice1.test"
        mock_uri = "record:ptr"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json="", status_code=404)

            with self.assertRaises(HTTPError) as context:
                self.infoblox_client.get_ptr_record_by_name(mock_fqdn)

        self.assertEqual(context.exception.response.status_code, 404)

    def test_get_ptr_record_by_ip_success(self):
        """Test get_ptr_record_by_ip success."""
        mock_ip = "10.0.0.1"
        mock_response = get_ptr_record_by_ip()
        mock_uri = "record:ptr"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_ptr_record_by_name(mock_ip)

        self.assertEqual(resp, mock_response["result"])

    def test_get_ptr_record_by_ip_fail(self):
        """Test get_ptr_record_by_ip success."""
        mock_ip = "10.0.0.2"
        mock_response = ""
        mock_uri = "record:ptr"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=404)
            with self.assertRaises(HTTPError) as context:
                self.infoblox_client.get_ptr_record_by_ip(mock_ip)

        self.assertEqual(context.exception.response.status_code, 404)

    def test_search_ipv4_address_success(self):
        """Test search_ipv4_address success."""
        mock_ip = "10.223.0.42"
        mock_response = search_ipv4_address()
        mock_uri = "search"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.search_ipv4_address(mock_ip)

        self.assertEqual(resp, mock_response["result"])

    def test_search_ipv4_address_fail(self):
        """Test get_host_by_record success."""
        mock_ip = "10.223.0.42"
        mock_response = ""
        mock_uri = "search"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=404)
            with self.assertRaises(HTTPError) as context:
                self.infoblox_client.search_ipv4_address(mock_ip)

        self.assertEqual(context.exception.response.status_code, 404)

    def test_get_network_containers(self):
        """Test get_network_containers success."""
        mock_response = get_network_containers()
        mock_uri = "networkcontainer"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_network_containers()

        self.assertEqual(resp, mock_response["result"])

    def test_get_network_containers_ipv6(self):
        """Test get_network_containers IPv6 success."""
        mock_response = get_network_containers_ipv6()
        mock_uri = "ipv6networkcontainer"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_network_containers(ipv6=True)

        self.assertEqual(resp, mock_response["result"])

    def test_get_network_views_success(self):
        """Test get_network_views."""
        mock_response = get_all_network_views()
        mock_uri = "networkview"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_network_views()

        self.assertEqual(resp, mock_response)

    def test_get_network_view_success(self):
        """Test get_network_view success."""
        mock_name = "dev"
        mock_response = get_network_view()
        mock_uri = "networkview"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_network_view(mock_name)

        self.assertEqual(resp, mock_response)

    def test_get_network_view_fail(self):
        """Test get_network_view fail."""
        mock_name = "dev"
        mock_response = ""
        mock_uri = "networkview"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=404)
            resp = self.infoblox_client.get_network_view(mock_name)

        self.assertEqual(resp, [])

    def test_get_default_dns_view_for_network_view(self):
        """Test get_default_dns_view_for_network_view success."""
        mock_name = "dev"
        mock_response = get_network_view()
        mock_uri = "networkview"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_default_dns_view_for_network_view(mock_name)

        self.assertEqual(resp, "default.dev")

    def test_get_dns_view_for_network_view_from_default(self):
        """Test get_dns_view_for_network_view using default view."""
        mock_name = "dev"
        mock_response = get_network_view()
        mock_uri = "networkview"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_dns_view_for_network_view(mock_name)

        self.assertEqual(resp, "default.dev")

    def test_get_dns_view_for_network_view_from_config(self):
        """Test get_dns_view_for_network_view using configured mapping."""
        mock_name = "dev"
        mock_network_view_to_dns_map = {"dev": "dev-view"}
        mock_response = get_network_view()
        mock_uri = "networkview"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            with unittest.mock.patch.object(
                self.infoblox_client, "network_view_to_dns_map", mock_network_view_to_dns_map
            ):
                resp = self.infoblox_client.get_dns_view_for_network_view(mock_name)

        self.assertEqual(resp, "dev-view")

    def test_get_authoritative_zones_for_dns_view(self):
        """Test get_authoritative_zones_for_dns_view."""
        mock_view = "dev"
        mock_response = get_authoritative_zones_for_dns_view()
        mock_uri = "zone_auth"

        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/{mock_uri}", json=mock_response, status_code=200)
            resp = self.infoblox_client.get_authoritative_zones_for_dns_view(mock_view)

        self.assertEqual(resp, mock_response["result"])

    def test_get_ext_attr_definitions(self):
        definitions = [{"name": "Owner", "type": "STRING", "flags": "I"}]
        with requests_mock.Mocker() as req:
            req.get(f"{LOCALHOST}/extensibleattributedef", json=definitions)
            self.assertEqual(self.infoblox_client.get_ext_attr_definitions(), definitions)
        self.assertEqual(req.last_request.qs["_return_fields"], ["name,type,flags"])

    def test_update_ext_attrs_puts_the_payload_to_the_ref(self):
        data = {"extattrs+": {"Owner": {"value": "b"}}}
        with requests_mock.Mocker() as req:
            req.put(f"{LOCALHOST}/network/abc", json="network/abc")
            self.infoblox_client.update_ext_attrs(ref="network/abc", data=data)
        self.assertEqual(req.last_request.json(), data)
