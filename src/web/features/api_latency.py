"""JSON API for the link-quality page, and its token API half (``/api/v1/latency``).

This host's own targets and results need a signed-in session, like the
resource monitor. Reading other consoles' results, importing fleet hosts and
pushing targets to them use the central management page's tokens, so they
need the same recent admin password check as that page.
"""

import ipaddress

from fleet import FleetError, call
from latency import LatencyError, fleet_address

# A pasted Clash config: the node reader takes up to 2 MiB of text, JSON escaping can add to that.
CLASH_BODY_LIMIT = 3 * 1024 * 1024

# LatencyError codes that name one input of a target: code -> (request key, reason).
TARGET_FIELDS = {"name_invalid": ("name", "format"), "address_invalid": ("address", "format"),
                 "exists": ("address", "exists")}


def target_problem(code, body):
    field, reason = TARGET_FIELDS.get(code, (None, None))
    if field is None:
        return {}
    value = body.get(field)
    if not isinstance(value, str) and value is not None:
        reason = "type"
    elif not str(value or "").strip():
        reason = "required"
    elif field == "name" and len(value.strip()) > 40:
        reason = "too_long"
    return {"field": field, "reason": reason}


def is_private(host):
    """Whether other hosts can hardly reach this address: private, loopback, link-local or CGNAT (Tailscale)."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost" or host.endswith((".local", ".lan", ".internal"))
    return (address.is_private or address.is_loopback or address.is_link_local
            or address in ipaddress.ip_network("100.64.0.0/10"))


def fleet_fetch(row, path):
    try:
        return call(row, "GET", path)
    except FleetError as error:
        raise LatencyError(str(error)) from None


def fleet_send(row, body):
    try:
        return call(row, "POST", "latency/targets", body)
    except FleetError as error:
        raise LatencyError(str(error)) from None


class LatencyApiMixin:
    API_ROUTES_LATENCY = {
        ("GET", "latency"): "api_latency",
        ("GET", "latency/detail"): "api_latency_detail",
        ("POST", "latency/add"): "api_latency_add",
        ("POST", "latency/edit"): "api_latency_edit",
        ("POST", "latency/delete"): "api_latency_delete",
        ("GET", "latency/fleet"): "api_latency_fleet",
        ("POST", "latency/import"): "api_latency_import",
        ("GET", "latency/matrix"): "api_latency_matrix",
        ("POST", "latency/push"): "api_latency_push",
        ("GET", "latency/clash"): "api_latency_clash",
        ("POST", "latency/clash/import"): "api_latency_clash_import",
        ("POST", "latency/clash/delete"): "api_latency_clash_delete",
        ("POST", "latency/clash/settings"): "api_latency_clash_settings",
    }

    def _latency_query(self):
        query = self.query_params()
        return (query.get("window") or ["day"])[0], (query.get("tz") or ["0"])[0]

    def api_latency(self):
        window, tz = self._latency_query()
        try:
            targets = self.context.LATENCY.summaries(window, tz)
        except LatencyError as error:
            return self.api_error(400, str(error))
        return self.api_ok({"targets": targets, "window": window})

    def api_latency_detail(self):
        query = self.query_params()
        try:
            return self.api_ok(self.context.LATENCY.detail((query.get("id") or [""])[0], (query.get("tz") or ["0"])[0],
                                                           kind=(query.get("kind") or ["entry"])[0]))
        except LatencyError as error:
            return self.api_error(404 if str(error) == "not_found" else 400, str(error))

    def api_latency_add(self):
        body = self.read_json()
        if body is None:
            return self.api_error(400, "invalid_request")
        try:
            row = self.context.LATENCY.add(body.get("name"), body.get("address"))
        except LatencyError as error:
            return self.api_error(400, str(error), **target_problem(str(error), body))
        return self.api_ok({"target": row})

    def api_latency_edit(self):
        body = self.read_json()
        if body is None:
            return self.api_error(400, "invalid_request")
        try:
            row = self.context.LATENCY.edit(body.get("id"), body.get("name"), body.get("address"))
        except LatencyError as error:
            if str(error) == "not_found":
                return self.api_error(404, "not_found")
            return self.api_error(400, str(error), **target_problem(str(error), body))
        return self.api_ok({"target": row})

    def api_latency_delete(self):
        body = self.read_json()
        try:
            self.context.LATENCY.remove(body.get("id") if body else None)
        except LatencyError as error:
            return self.api_error(404, str(error))
        return self.api_ok()

    # -- Clash nodes ------------------------------------------------------------------------------

    def api_latency_clash(self):
        window, tz = self._latency_query()
        try:
            return self.api_ok(self.context.LATENCY.clash_summaries(window, tz))
        except LatencyError as error:
            return self.api_error(400, str(error))

    def api_latency_clash_import(self):
        body = self.read_json_large(CLASH_BODY_LIMIT)
        if body is None:
            return self.api_error(400, "invalid_request")
        try:
            result = self.context.LATENCY.clash_import(body.get("text"))
        except LatencyError as error:
            return self.api_error(400, str(error), **({"field": "text"} if str(error) != "too_many" else {}))
        self.audit("latency_clash_imported", f"{result['added']}+{result['updated']}")
        return self.api_ok(result)

    def api_latency_clash_delete(self):
        body = self.read_json()
        if body is None or not (isinstance(body.get("id"), str) or body.get("all") is True):
            return self.api_error(400, "invalid_request")
        try:
            self.context.LATENCY.clash_remove(None if body.get("all") is True else body["id"])
        except LatencyError as error:
            return self.api_error(404, str(error))
        if body.get("all") is True:
            self.audit("latency_clash_cleared", "")
        return self.api_ok()

    def api_latency_clash_settings(self):
        body = self.read_json()
        if body is None:
            return self.api_error(400, "invalid_request")
        try:
            self.context.LATENCY.clash_settings(body.get("url"))
        except LatencyError as error:
            return self.api_error(400, str(error), field="url")
        return self.api_ok()

    # -- central management --------------------------------------------------------------------

    def _latency_fleet_allowed(self):
        """The fleet half needs the admin check and the central management switch."""
        if not self._security_allowed():
            return False
        if not self.context.module_feature_enabled(self.context.BASE_DIR, "fleet"):
            self.api_error(409, "fleet_closed")
            return False
        return True

    def api_latency_fleet(self):
        if not self._latency_fleet_allowed():
            return
        hosts = []
        for row in self.context.FLEET.hosts():
            try:
                host, port = fleet_address(row["url"])
            except LatencyError:
                continue
            hosts.append({"id": row["id"], "name": row["name"], "address": row["url"].split("//", 1)[1].rstrip("/"),
                          "private": is_private(host)})
        return self.api_ok({"hosts": hosts})

    def api_latency_import(self):
        if not self._latency_fleet_allowed():
            return
        body = self.read_json()
        ids = body.get("ids") if body else None
        if not isinstance(ids, list) or not ids or not all(isinstance(item, str) for item in ids):
            return self.api_error(400, "invalid_request")
        added, skipped = 0, 0
        for row in self.context.FLEET.hosts():
            if row["id"] not in ids:
                continue
            try:
                self.context.LATENCY.add(row["name"][:40], row["url"].split("//", 1)[1].rstrip("/"))
                added += 1
            except LatencyError as error:
                if str(error) != "exists":
                    return self.api_error(400, str(error), added=added)
                skipped += 1
        return self.api_ok({"added": added, "skipped": skipped})

    def api_latency_matrix(self):
        if not self._latency_fleet_allowed():
            return
        window, tz = self._latency_query()
        refresh = (self.query_params().get("refresh") or [""])[0] == "1"
        try:
            result = self.context.LATENCY.matrix(self.context.FLEET.hosts(), fleet_fetch, self.context.server_label(),
                                                 window, tz, refresh=refresh)
        except LatencyError as error:
            return self.api_error(400, str(error))
        return self.api_ok(result)

    def api_latency_push(self):
        if not self._latency_fleet_allowed():
            return
        body = self.read_json()
        try:
            results = self.context.LATENCY.push(self.context.FLEET.hosts(), body.get("ids") if body else None,
                                                fleet_send)
        except LatencyError as error:
            return self.api_error(400, str(error))
        self.audit("latency_targets_pushed", f"{sum(1 for result in results.values() if result['ok'])}/{len(results)}")
        return self.api_ok({"results": results})

    # -- token API -----------------------------------------------------------------------------

    def v1_latency(self):
        if not self.context.module_feature_enabled(self.context.BASE_DIR, "latency"):
            return self.api_error(403, "feature_closed")
        query = self.query_params()
        try:
            targets = self.context.LATENCY.summaries((query.get("window") or ["day"])[0], (query.get("tz") or ["0"])[0])
        except LatencyError as error:
            return self.api_error(400, str(error))
        return self.api_ok({"targets": [{"name": row["name"], "host": row["host"], "port": row["port"],
                                         "source": row["source"], **(row["stats"] or {"rtt": None, "jitter": None,
                                                                                     "loss": None, "sent": 0})}
                                        for row in targets]})

    def v1_latency_targets(self):
        if not self.context.module_feature_enabled(self.context.BASE_DIR, "latency"):
            return self.api_error(403, "feature_closed")
        body = self.read_json()
        try:
            count = self.context.LATENCY.sync(body.get("targets") if body else None)
        except LatencyError as error:
            return self.api_error(400, str(error))
        self.audit("latency_targets_synced", f'{count} (API: {self._token_entry.get("name")})')
        return self.api_ok({"targets": count})
