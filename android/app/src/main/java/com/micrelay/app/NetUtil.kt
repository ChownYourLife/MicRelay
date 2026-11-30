package com.micrelay.app

import java.net.Inet4Address
import java.net.NetworkInterface
import java.util.Collections

object NetUtil {
    class LocalAddress(val address: String, val iface: String)

    // Mobile-data and VPN interfaces: a PC on the Wi-Fi can't reach the phone through these.
    private val SKIP_PREFIXES = listOf("rmnet", "ccmni", "pdp", "clat", "v4-", "dummy", "tun", "ppp", "ipsec")

    /** IPv4 addresses a PC could use to reach this phone; Wi-Fi first. */
    fun localAddresses(): List<LocalAddress> {
        val result = ArrayList<LocalAddress>()
        try {
            val interfaces = NetworkInterface.getNetworkInterfaces() ?: return result
            for (ni in Collections.list(interfaces)) {
                if (!ni.isUp || ni.isLoopback) continue
                val name = ni.name ?: continue
                if (SKIP_PREFIXES.any { name.startsWith(it) }) continue
                for (addr in Collections.list(ni.inetAddresses)) {
                    if (addr is Inet4Address && !addr.isLoopbackAddress && !addr.isLinkLocalAddress) {
                        val text = addr.hostAddress ?: continue
                        result.add(LocalAddress(text, name))
                    }
                }
            }
        } catch (e: Exception) {
            // SocketException on some devices while networks change; just report what we have
        }
        result.sortBy { if (it.iface.startsWith("wlan")) 0 else 1 }
        return result
    }
}
