var PROXY_DOMAINS = ["selected.invalid"];

function FindProxyForURL(url, host) {
  host = host.toLowerCase().replace(/\.$/, "");
  for (var i = 0; i < PROXY_DOMAINS.length; i++) {
    var d = PROXY_DOMAINS[i];
    if (host === d || shExpMatch(host, "*." + d)) {
      return "PROXY 127.0.0.1:8080; DIRECT";
    }
  }
  return "DIRECT";
}
