"""Constants for the Altice / MEO FiberGateway integration."""

DOMAIN = "fgw_router_ext"

# Hardcoded Options - Edit these manually and restart Home Assistant
HARDCODED_SCAN_INTERVAL = 120        # Time in seconds between router scans
HARDCODED_TRACK_NEW_DEVICES = False  # True to automatically enable new devices, False to keep them disabled

# Name priority for a device: manual_macs.txt  >  router hostname  >  "Device <MAC>"
HARDCODED_USE_ROUTER_HOSTNAMES = True  # False to ignore the router's Hostname column

# File (inside the Home Assistant config folder) with "MAC=Friendly Name" lines
MANUAL_MACS_FILENAME = "manual_macs.txt"
