"""analytics command handlers."""
from __future__ import annotations

import argparse
from tradeplans import conf
from tradeplans.cli.errors import CommandError


def run(args: argparse.Namespace) -> int:
    if args.command == "analytics" and args.analytics_command == "calculate":
        from tradeplans.portfolio.metrics import show_position_metric

        show_position_metric(args.position_id, args.metric)
        return 0

    if args.command == "analytics" and args.analytics_command == "history":
        import json
        from datetime import date
        from tradeplans.brokers.schwab.market_data import get_price_history
        from tradeplans.cli.formatting import parse_fields, print_fields

        if args.limit < 0:
            raise CommandError("--limit must be nonnegative")
        if args.metric != "price":
            from tradeplans.analytics.service import calculate_market, resolve_metric

            # Reject incompatible candle-only settings rather than silently ignore them.
            resolve_metric(args.metric)
            if args.fields is not None or args.json:
                raise CommandError("--fields and --json only apply to --metric price")
            if (args.period_type, args.period, args.frequency_type, args.frequency,
                args.start, args.end, args.extended_hours, args.limit) != (
                conf.HISTORY_PERIOD_TYPE, conf.HISTORY_PERIOD,
                conf.HISTORY_FREQUENCY_TYPE, conf.HISTORY_FREQUENCY,
                None, None, False, conf.HISTORY_DISPLAY_LIMIT
            ):
                raise CommandError("History range/frequency/limit options only apply to --metric price")
            print(json.dumps(calculate_market(args.symbol, (args.metric,)), indent=2))
            return 0
        fields = parse_fields(args.fields) if args.fields is not None else None
        result = get_price_history(
            args.symbol, period_type=args.period_type, period=args.period,
            frequency_type=args.frequency_type, frequency=args.frequency,
            start=date.fromisoformat(args.start) if args.start else None,
            end=date.fromisoformat(args.end) if args.end else None,
            extended_hours=args.extended_hours,
        )
        if args.json:
            print(json.dumps(result, indent=2))
        elif fields is not None:
            candles = result["candles"]
            print_fields(candles[-args.limit:] if args.limit else [], fields)
        else:
            candles = result["candles"]
            print(f"{result.get('symbol', args.symbol)}: {len(candles)} candles")
            for candle in (candles[-args.limit:] if args.limit else []):
                print(f"{candle.get('datetime')}  "
                      f"O:{candle.get('open')} H:{candle.get('high')} "
                      f"L:{candle.get('low')} C:{candle.get('close')} "
                      f"V:{candle.get('volume')}")
        return 0
    raise CommandError("Unknown command")
