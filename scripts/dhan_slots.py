"""Option-chain pacing shared by every engine on the same Dhan token.

Dhan allows 1 option-chain request every 3 s. The paper engines run as separate
GitHub jobs at the same time and cannot see each other's calls; on 28 and 30 Dec
2026 HA-BB and the Wed strangle collided about once a minute and Dhan answered
805 "Too many requests" (287 times on 30 Dec). They now share the wall clock:
every minute is cut into 15 slots of 4 s, and each engine calls the option chain
only at the start of a slot it owns, at most once per slot. So no two
option-chain calls on the token, from any of these engines, start less than 4 s
apart.

    slot   0  1  2  3  4  5  6  7  8  9 10 11 12 13 14
    sec    0  4  8 12 16 20 24 28 32 36 40 44 48 52 56
    owner  C  H  H  H  H  H  H  W  H  H  H  C  H  H  H

    H = HA-BB option paper   W = Wed strangle paper   C = call momentum screener

Any new engine that calls /optionchain on this token must take slots from here.
"""
import time

SLOT = 4.0
PER_MIN = 15
OWNERS = {"wed": [7], "call": [0, 11]}
OWNERS["habb"] = [i for i in range(PER_MIN)
                  if not any(i in v for v in OWNERS.values())]
_last = {}


def wait(owner="habb"):
    """Block until the start of the next slot that `owner` owns."""
    mine = OWNERS.get(owner, OWNERS["habb"])
    while True:
        t = time.time()
        n = int(t // SLOT)
        if n % PER_MIN in mine and n != _last.get(owner) and t - n * SLOT < 0.5:
            _last[owner] = n
            return
        time.sleep(max(0.01, (n + 1) * SLOT - t + 0.02))
