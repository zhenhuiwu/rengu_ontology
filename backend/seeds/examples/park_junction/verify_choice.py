def verify_park_bus_junction(bus_no: str, proposal: dict[str, object]) -> dict[str, object]:
    bus = ont.get_object("ParkSimBus", bus_no)
    location = bus["position"]
    direct = bus["direct_minutes"]
    via = bus["via_first"] + bus["via_remaining"]
    direct_open = bus["direct_lane"] == "开放"
    via_open = bus["via_open"] == "开放"
    next_stop = proposal["nextStop"]
    observed = (
        proposal["at"] == location
        and proposal["directMinutes"] == direct
        and proposal["viaMinutes"] == via
        and proposal["directOpen"] == direct_open
        and proposal["viaOpen"] == via_open
    )
    record = {
        "decision_from": location, "decision_to": next_stop,
        "seen_direct": direct, "seen_via": via,
        "seen_direct_open": bus["direct_lane"], "seen_via_open": bus["via_open"],
        "decision_state": "等待有效决策", "gap_minutes": -1,
    }
    if location == bus["junction"] and direct >= 0 and bus["via_first"] >= 0 and bus["via_remaining"] >= 0 and observed:
        candidates = {}
        if direct_open:
            candidates[bus["terminus"]] = direct
        if via_open:
            candidates[bus["via_stop"]] = via
        if candidates and next_stop in candidates:
            least = min(candidates.values())
            cost = candidates[next_stop]
            record["gap_minutes"] = cost - least
            if cost == least:
                record["position"] = next_stop
                record["decision_state"] = "已核验"
    return ont.edit.batch(ont.edit.modify("ParkSimBus", bus_no, record))
