"""Reference only: generator functions tailored to contracts/cadastral-parcels.yaml.

Shows the interface, not a layout to reuse. Create a contract-specific module at out/<contract-id>/generator.py.
Traits: street blocks separated by roads; each block cut into narrow lots facing the street, some split front/back.
"""

from synth_geo_preview.generate import entity, poly


def parcels(ctx):
    """Street blocks separated by roads, each cut into slightly irregular parcels (Dutch residential edge)."""
    rng, half = ctx.rng, ctx.half
    columns, rows, road, jitter = 3, 3, 12.0, 10.0

    def spans(lo, hi, n, gap):
        weights = [rng.uniform(0.7, 1.3) for _ in range(n)]
        usable, pos, out = hi - lo - (n - 1) * gap, lo, []
        for w in weights:
            size = usable * w / sum(weights)
            out.append((pos, pos + size))
            pos += size + gap
        return out

    def cuts(lo, hi, n):
        """n-1 inner cut positions between lo and hi, each shifted a little at both ends of the cut."""
        inner = [a for a, _ in spans(lo, hi, n, 0)][1:]
        return [
            (c + rng.uniform(-jitter, jitter), c + rng.uniform(-jitter, jitter))
            for c in inner
        ]

    ents, block = [], 0
    for y0, y1 in spans(-half, half, rows, road):
        for x0, x1 in spans(-half, half, columns, road):
            block += 1
            xs = [(x0, x0)] + cuts(x0, x1, rng.randint(3, 6)) + [(x1, x1)]
            for (a0, a1), (b0, b1) in zip(xs, xs[1:]):
                if rng.random() < 0.5:
                    t = 0.5 + rng.uniform(-jitter, jitter) / (y1 - y0)
                    ym = y0 + t * (y1 - y0)
                    am, bm = a0 + t * (a1 - a0), b0 + t * (
                        b1 - b0
                    )  # stay on the slanted side cuts
                    lots = [
                        [(a0, y0), (b0, y0), (bm, ym), (am, ym)],
                        [(am, ym), (bm, ym), (b1, y1), (a1, y1)],
                    ]
                else:
                    lots = [[(a0, y0), (b0, y0), (b1, y1), (a1, y1)]]
                ents.extend(entity({"main": poly(q)}, block=block) for q in lots)
    return ents
