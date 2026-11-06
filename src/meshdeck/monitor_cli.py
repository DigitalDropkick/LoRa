"""Local monitoring; optional device collection requires explicit transmission opt-in."""

import json

from meshdeck.intelligence import intelligence_report
from meshdeck.model import MeshError


def add_parser(sub):
    parser = sub.add_parser(
        "monitor", help="Power/readiness evidence and opt-in stale telemetry collection"
    )
    parser.add_argument("--scope", required=True)
    actions = parser.add_subparsers(dest="monitor_action", required=True)
    show = actions.add_parser("show")
    show.add_argument("--days", type=int, choices=(1, 7, 30, 90), default=7)
    configure = actions.add_parser("configure")
    configure.add_argument("node")
    configure.add_argument("--set", action="append", required=True, metavar="KEY=JSON")
    actions.add_parser("alerts")
    actions.add_parser("stations")
    path = actions.add_parser("path")
    path.add_argument("source")
    path.add_argument("destination")
    path.add_argument("--label", required=True)
    path.add_argument("--hours", type=float, default=24)
    path.add_argument("--min-tests", type=int, default=3)
    path.add_argument("--rf-required", action="store_true")
    field = actions.add_parser("field")
    field.add_argument("destination")
    field.add_argument("--latitude", type=float, required=True)
    field.add_argument("--longitude", type=float, required=True)
    field.add_argument("--consent-location", action="store_true")
    field.add_argument("--trace")
    field.add_argument("--label", default="")
    field.add_argument("--privacy", choices=("private", "generalized"), default="private")
    field.add_argument(
        "--result", choices=("operator-reported-response", "unconfirmed"), default="unconfirmed"
    )
    field.add_argument("--configuration", default="")
    drill = actions.add_parser("drill")
    drill.add_argument("--label", default="")
    drill.add_argument("--finish", metavar="DRILL_ID")
    collection = actions.add_parser("collection", help="Stale-only device telemetry collection")
    commands = collection.add_subparsers(dest="collection_action", required=True)
    commands.add_parser("status")
    setup = commands.add_parser("set")
    setup.add_argument("node")
    setup.add_argument("--minutes", type=float, default=60)
    setup.add_argument("--disabled", action="store_true")
    run = commands.add_parser("run", help="Preview due nodes; sending requires --allow-transmit")
    run.add_argument("--allow-transmit", action="store_true")


def execute(args, store):
    scope, action = args.scope, args.monitor_action
    if action == "collection":
        if args.collection_action == "set":
            return store.configure_collection(scope, args.node, args.minutes, not args.disabled)
        if args.collection_action == "status":
            return store.collection_status(scope)
        from meshdeck.daemon import default_socket_path
        from meshdeck.telemetry_collection import collect_once

        return collect_once(
            store, scope, args.socket or default_socket_path(), allow_transmit=args.allow_transmit
        )
    if action == "configure":
        changes = {}
        for entry in args.set:
            try:
                key, value = entry.split("=", 1)
                changes[key] = json.loads(value)
            except (ValueError, TypeError) as exc:
                raise MeshError(
                    "Use --set key=JSON-value, including quotes around strings."
                ) from exc
        return store.set_monitoring_policy(scope, args.node, changes)
    if action == "alerts":
        return store.monitor_alert_history(scope)
    if action == "stations":
        return [{k: v for k, v in s.items() if k != "snapshot"} for s in store.stations()]
    if action == "path":
        return {
            "path": store.set_readiness_path(
                scope,
                args.source,
                args.destination,
                args.label,
                args.hours,
                args.min_tests,
                args.rf_required,
            )
        }
    if action == "field":
        return {
            "field_test": store.save_field_test(
                scope,
                args.destination,
                args.latitude,
                args.longitude,
                consent=args.consent_location,
                diagnostic_ident=args.trace,
                label=args.label,
                privacy=args.privacy,
                result=args.result,
                configuration=args.configuration,
            )
        }
    if action == "drill":
        return {
            "drill": store.drill(scope, args.label, ident=args.finish, finish=bool(args.finish)),
            "transmissions": 0,
        }
    station = next((s for s in store.stations() if s["scope"] == scope), None)
    return intelligence_report(
        store, station["snapshot"] if station else {"scope": scope, "nodes": []}, days=args.days
    )
