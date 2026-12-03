"""Resolve standard option metadata from an exact Schwab chain contract."""
from datetime import date, datetime
from decimal import Decimal
import re

from tradeplans.brokers.schwab.market_data import get_option_chain, iter_option_contracts
from tradeplans.strategy.contracts import Equity, Option
from tradeplans.strategy.resolver import ContractResolutionError


def resolve_option(symbol):
    match = re.fullmatch(r"([A-Z0-9.]{1,6}) +([0-9]{6})([CP])([0-9]{8})", symbol)
    if match is None:
        raise ContractResolutionError("Unsupported option identifier")
    root, encoded, right, strike = match.groups()
    expiry = date(2000 + int(encoded[:2]), int(encoded[2:4]), int(encoded[4:6]))
    chain = get_option_chain(root, contract_type="CALL" if right == "C" else "PUT",
                             from_date=expiry, to_date=expiry)
    matches = [contract for _, _, _, contract in iter_option_contracts(chain)
               if contract.get("symbol") == symbol]
    if len(matches) != 1:
        raise ContractResolutionError("Exact option contract not found")
    item = matches[0]
    # Restrict adoption to standard physically settled equity options.
    # Do not infer missing metadata from the OCC identifier.
    if (item.get("nonStandard") is not False or item.get("mini") is not False
            or item.get("settlementType") not in {"P", "PHYSICAL"}
            or item.get("exerciseType") not in {"A", "AMERICAN"}
            or item.get("multiplier") != 100):
        raise ContractResolutionError("Unsupported or incomplete standard equity option terms")
    expiration = datetime.fromisoformat(item["expirationDate"].replace("Z", "+00:00"))
    if expiration.date() != expiry or expiration.tzinfo is None:
        raise ContractResolutionError("Invalid option expiration metadata")
    if Decimal(str(item["strikePrice"])) != Decimal(strike) / 1000:
        raise ContractResolutionError("Option strike metadata differs")
    if item.get("putCall") != ("CALL" if right == "C" else "PUT"):
        raise ContractResolutionError("Option right metadata differs")
    return Option(name=symbol, underlying=Equity(root), expiration=expiration,
                  strike=Decimal(strike) / 1000,
                  right=Option.Right.CALL if right == "C" else Option.Right.PUT,
                  multiplier=Decimal(100), settlement_type=Option.Settlement.PHYSICAL,
                  exercise_type=Option.Exercise.AMERICAN)
