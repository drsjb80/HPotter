"""VPN/datacenter IP detection for HPotter.

Identifies connections from known VPN and hosting providers by looking up
the source IP's ASN (Autonomous System Number) in MaxMind's free
GeoLite2-ASN database and checking it against a list of known
datacenter/VPN provider ASNs.

The lookup is local: no network call, no rate limit, and attacker IPs are
not sent to a third party. Without the database file the check is off and
every IP counts as non-VPN.
"""

import os

from src.logger import logger

try:
    import geoip2.database
    import geoip2.errors
except ImportError:
    geoip2 = None

DEFAULT_ASN_DATABASE = 'GeoLite2/GeoLite2-ASN.mmdb'

DATACENTER_ASNS = {
    # AWS
    16509, 14061, 13174, 54115, 63949, 35994, 61871,
    # Microsoft Azure
    8075, 8068,
    # Google Cloud
    15169, 19527,
    # Vultr
    20473,
    # Hetzner
    24940,
    # OVH
    16276,
    # Contabo
    51167,
    # FastHTTP
    39798,
    # Hurricane Electric
    6939,
    # NForce Entertainment
    8452,
    # ColoCrossing
    36352,
    # Packet (Equinix Metal)
    33387,
    # Scaleway
    12876,
    # Upcloud
    9822,
    # Exoscale
    197068,
}


class VPNChecker:
    """Looks up IPs in a GeoLite2-ASN database reader.

    maxminddb readers are safe for concurrent reads, so one reader is
    shared by every handler thread without a lock.
    """

    def __init__(self, reader):
        self.reader = reader

    def _get_asn(self, ip_str):
        """Return the IP's ASN as an integer, or None if it isn't known."""
        try:
            return self.reader.asn(ip_str).autonomous_system_number
        except geoip2.errors.AddressNotFoundError:
            return None
        except ValueError as exc:
            # Not a valid IP address for this database.
            logger.debug(f'ASN lookup failed for {ip_str}: {exc}')
            return None

    def is_vpn(self, ip_str):
        """Check if an IP is from a known VPN/datacenter provider.

        Args:
            ip_str: IP address string

        Returns:
            True if the IP's ASN matches a known VPN/datacenter provider.
        """
        asn = self._get_asn(ip_str)
        if asn is None:
            logger.debug(f'No ASN for {ip_str}, treating as non-VPN')
            return False

        is_datacenter = asn in DATACENTER_ASNS
        logger.debug(f'IP {ip_str}: ASN {asn}, datacenter={is_datacenter}')
        return is_datacenter


_checker = None


def init_vpn_checker(database_path=DEFAULT_ASN_DATABASE):
    """Open the GeoLite2-ASN database; return False if the check is off."""
    global _checker
    _checker = None

    if geoip2 is None:
        logger.info('geoip2 not installed; VPN check disabled')
        return False
    if not os.path.exists(database_path):
        logger.info(f'{database_path} not found; VPN check disabled')
        return False

    try:
        _checker = VPNChecker(geoip2.database.Reader(database_path))
    except Exception as exc:
        logger.warning(f'Could not open {database_path}: {exc}; VPN check disabled')
        return False

    logger.info(f'VPN checker using {database_path}')
    return True


def is_vpn(ip_str):
    """Check if an IP is likely a VPN/datacenter IP.

    Returns False gracefully if the VPN checker is not initialized.
    """
    if _checker is None:
        return False
    return _checker.is_vpn(ip_str)
