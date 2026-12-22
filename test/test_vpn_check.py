"""Tests for VPN/datacenter detection."""

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import geoip2.errors

from src import vpn_check
from src.vpn_check import DATACENTER_ASNS, VPNChecker, init_vpn_checker, is_vpn

ASN_DATABASE = vpn_check.DEFAULT_ASN_DATABASE


class FakeReader:
    """Stands in for geoip2.database.Reader with a fixed IP -> ASN table."""

    def __init__(self, asns):
        self.asns = asns

    def asn(self, ip_str):
        if ip_str not in self.asns:
            raise geoip2.errors.AddressNotFoundError(ip_str)
        return SimpleNamespace(autonomous_system_number=self.asns[ip_str])


class TestVPNChecker(unittest.TestCase):
    def test_aws_ip_is_vpn(self):
        checker = VPNChecker(FakeReader({'52.0.0.1': 16509}))
        self.assertTrue(checker.is_vpn('52.0.0.1'))

    def test_azure_ip_is_vpn(self):
        checker = VPNChecker(FakeReader({'13.0.0.1': 8075}))
        self.assertTrue(checker.is_vpn('13.0.0.1'))

    def test_regular_isp_is_not_vpn(self):
        checker = VPNChecker(FakeReader({'203.0.113.1': 1234}))
        self.assertFalse(checker.is_vpn('203.0.113.1'))

    def test_ip_missing_from_database_is_not_vpn(self):
        checker = VPNChecker(FakeReader({}))
        self.assertFalse(checker.is_vpn('198.51.100.7'))

    def test_invalid_ip_is_not_vpn(self):
        # maxminddb raises ValueError for strings that aren't IP addresses.
        reader = Mock()
        reader.asn.side_effect = ValueError('not an IP')
        self.assertFalse(VPNChecker(reader).is_vpn('not-an-ip'))

    def test_unknown_asn_is_not_vpn(self):
        # GeoLite2 can return a record with no ASN.
        checker = VPNChecker(FakeReader({'192.0.2.1': None}))
        self.assertFalse(checker.is_vpn('192.0.2.1'))

    def test_datacenter_asns_populated(self):
        self.assertGreater(len(DATACENTER_ASNS), 10)
        self.assertIn(16509, DATACENTER_ASNS)  # AWS
        self.assertIn(8075, DATACENTER_ASNS)   # Azure
        self.assertIn(15169, DATACENTER_ASNS)  # Google Cloud


class TestInitVPNChecker(unittest.TestCase):
    def setUp(self):
        # init_vpn_checker sets module state; put it back after each test.
        patcher = patch.object(vpn_check, '_checker', None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_is_vpn_false_when_not_initialized(self):
        self.assertFalse(is_vpn('52.0.0.1'))

    def test_missing_database_disables_check(self):
        missing = os.path.join(tempfile.gettempdir(), 'no-such-GeoLite2-ASN.mmdb')
        self.assertFalse(init_vpn_checker(missing))
        self.assertFalse(is_vpn('52.0.0.1'))

    def test_opens_database_and_checks_ips(self):
        with tempfile.NamedTemporaryFile(suffix='.mmdb') as database, \
             patch('src.vpn_check.geoip2.database.Reader',
                   return_value=FakeReader({'52.0.0.1': 16509})) as reader_class:
            self.assertTrue(init_vpn_checker(database.name))
            reader_class.assert_called_once_with(database.name)
        self.assertTrue(is_vpn('52.0.0.1'))
        self.assertFalse(is_vpn('203.0.113.1'))

    def test_unreadable_database_disables_check(self):
        with tempfile.NamedTemporaryFile(suffix='.mmdb') as database, \
             patch('src.vpn_check.geoip2.database.Reader',
                   side_effect=ValueError('corrupt database')):
            self.assertFalse(init_vpn_checker(database.name))
        self.assertFalse(is_vpn('52.0.0.1'))

    def test_makes_no_network_calls(self):
        # Attacker IPs must not be sent to a third party.
        self.assertFalse(hasattr(vpn_check, 'requests'))


@unittest.skipUnless(os.path.exists(ASN_DATABASE), f'{ASN_DATABASE} not downloaded')
class TestRealASNDatabase(unittest.TestCase):
    def test_google_dns_is_datacenter(self):
        import geoip2.database
        with geoip2.database.Reader(ASN_DATABASE) as reader:
            self.assertTrue(VPNChecker(reader).is_vpn('8.8.8.8'))


if __name__ == '__main__':
    unittest.main()
