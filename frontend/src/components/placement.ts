/**
 * Where each floating card sits on the map: beside its own station's dot, joined to it by
 * a short line. Pure geometry in stage pixels, so the same hour on the same screen always
 * lays out the same way.
 */

export type Point = { x: number; y: number };
export type Rect = { x: number; y: number; w: number; h: number };

/** One card to place: its station, its size, and whether it is open. */
export type Item = { id: number; w: number; h: number; open?: boolean };

/** What the cards must work around. */
export type Ground = {
  width: number;
  height: number;
  /** Every station's dot, cards or not. */
  dots: Map<number, Point>;
  /** Things no card may cover: the day total, the map key, the hour notice. */
  keep: Rect[];
};

/** The dot's radius, plus a little air, that a card keeps clear of. */
const DOT = 13;
/** How close a card may come to the stage's edge. */
const EDGE = 10;
/** How far along its own side a card may slide past its dot: 0.5 is centred. */
const SHIFTS = [0.5, 0.3, 0.7, 0.12, 0.88, 0, 1];
/** More shifts, for a crowded hour: past the dot's corner, so a card may sit off to one side. */
const WIDE_SHIFTS = [...SHIFTS, -0.25, 1.25, -0.6, 1.6];
/** Distances tried between a dot and its card, nearest first. */
const GAPS = [12, 26, 44, 66, 92, 124, 160, 205, 260, 330, 410];
/** Costs that rule a place out, in order of how bad they are. A card on another card or on
 * the page's labels costs more than any number of the others together, so a crowded hour
 * gives up tidy lines before it covers a dot, and a dot before it stacks cards. */
const COVERS = 1e9;
const COVERS_DOT = 1e7;
const LINE_THROUGH_CARD = 4e5;
const LINES_CROSS = 3e5;

export function overlaps(a: Rect, b: Rect, gap = 0): boolean {
  return !(
    a.x + a.w + gap <= b.x ||
    b.x + b.w + gap <= a.x ||
    a.y + a.h + gap <= b.y ||
    b.y + b.h + gap <= a.y
  );
}

const turnsLeft = (a: Point, b: Point, c: Point) =>
  (c.y - a.y) * (b.x - a.x) > (b.y - a.y) * (c.x - a.x);

/** Whether segment ab crosses segment cd. */
function crosses(a: Point, b: Point, c: Point, d: Point): boolean {
  return turnsLeft(a, c, d) !== turnsLeft(b, c, d) && turnsLeft(a, b, c) !== turnsLeft(a, b, d);
}

/** Whether segment ab runs through rectangle r. */
function cutsThrough(a: Point, b: Point, r: Rect): boolean {
  const corners = [
    { x: r.x, y: r.y },
    { x: r.x + r.w, y: r.y },
    { x: r.x + r.w, y: r.y + r.h },
    { x: r.x, y: r.y + r.h },
  ];
  return corners.some((c, i) => crosses(a, b, c, corners[(i + 1) % 4] as Point));
}

/** How far point `q` is from segment ab. */
function distanceToSegment(q: Point, a: Point, b: Point): number {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const along =
    dx === 0 && dy === 0 ? 0 : ((q.x - a.x) * dx + (q.y - a.y) * dy) / (dx * dx + dy * dy);
  const t = Math.min(Math.max(along, 0), 1);
  return Math.hypot(q.x - (a.x + t * dx), q.y - (a.y + t * dy));
}

/** The point of `r` nearest to `p`: where a card's line meets it. */
export function nearestPoint(r: Rect, p: Point): Point {
  return {
    x: Math.min(Math.max(p.x, r.x), r.x + r.w),
    y: Math.min(Math.max(p.y, r.y), r.y + r.h),
  };
}

/** The line from a dot's edge to its card, or null when the card touches the dot. */
export function leader(card: Rect, dot: Point): { from: Point; to: Point } | null {
  const to = nearestPoint(card, dot);
  const length = Math.hypot(to.x - dot.x, to.y - dot.y);
  if (length <= DOT - 1) return null;
  const from = {
    x: dot.x + ((to.x - dot.x) / length) * 9,
    y: dot.y + ((to.y - dot.y) / length) * 9,
  };
  return { from, to };
}

/** A small random number generator from a fixed seed, so every layout repeats exactly. */
function seeded(seed: number): () => number {
  let state = seed;
  return () => {
    state = (state * 16_807) % 2_147_483_647;
    return state / 2_147_483_647;
  };
}

/** What `place` may take besides the cards: see `place`. */
export type Options = {
  /** Each card's old place: a card that must move stays as near it as it can. */
  stay?: Map<number, Rect>;
  /** Places already taken, which never move: new cards are placed around them. */
  fixed?: Map<number, Rect>;
  /** How many orders to try the cards in. */
  attempts?: number;
  /** Whether a card may also sit past its dot's corner: for a crowded hour. */
  wide?: boolean;
  /** The room kept between two cards: less only for a crowded hour. */
  air?: number;
};

/**
 * The best place for each card: as near its dot as it can be, never on another card, a
 * dot or anything in `keep`, with no line through a card or a dot and no two lines
 * crossing. A long line costs more than in proportion, so no card is sent far away to
 * spare the rest. The cards are tried in several orders from a fixed seed, and the tidiest
 * result wins, so the same input always gives the same places. Returns the `fixed` places
 * too.
 */
export function place(
  items: Item[],
  ground: Ground,
  { stay, fixed = new Map(), attempts = stay ? 80 : 400, wide = false, air = 10 }: Options = {},
): Map<number, Rect> {
  const dot = (id: number) => ground.dots.get(id) ?? { x: ground.width / 2, y: ground.height / 2 };
  const size = new Map(items.map((item) => [item.id, item]));
  const ids = items.map((item) => item.id);
  // Cards in a crowd go first: they have the fewest good places.
  const crowd = (id: number) =>
    ids.filter((o) => o !== id && Math.hypot(dot(o).x - dot(id).x, dot(o).y - dot(id).y) < 300)
      .length;
  const first = [...ids].sort((a, b) => crowd(b) - crowd(a) || a - b);

  const bestFor = (id: number, at: Map<number, Rect>): { cost: number; rect: Rect } => {
    const p = dot(id);
    const { w, h, open } = size.get(id) as Item;
    let best: { cost: number; rect: Rect } | null = null;
    for (const gap of GAPS) {
      for (const shift of wide ? WIDE_SHIFTS : SHIFTS) {
        const sides: [boolean, number, number][] = [
          [false, p.x + DOT + gap, p.y - h * shift],
          [false, p.x - DOT - gap - w, p.y - h * shift],
          [true, p.x - w * shift, p.y - DOT - gap - h],
          [true, p.x - w * shift, p.y + DOT + gap],
        ];
        for (const [vertical, x, y] of sides) {
          if (x < EDGE || y < EDGE || x + w > ground.width - EDGE || y + h > ground.height - EDGE) {
            continue;
          }
          const rect = { x, y, w, h };
          // The cheap part first: a place already dearer than the best so far is skipped.
          const end = nearestPoint(rect, p);
          const length = Math.hypot(end.x - p.x, end.y - p.y);
          let cost =
            length * 10 + length * length * 0.3 + (vertical ? 45 : 0) + Math.abs(shift - 0.5) * 30;
          const was = stay?.get(id);
          if (was) cost += Math.hypot(was.x - x, was.y - y) * (open ? 2 : 6);
          if (best && cost >= best.cost) continue;
          for (const kept of ground.keep) if (overlaps(rect, kept)) cost += COVERS;
          for (const [other, there] of at) {
            if (other !== id && overlaps(rect, there, air)) cost += COVERS;
          }
          if (best && cost >= best.cost) continue;
          for (const [station, q] of ground.dots) {
            if (station === id) continue;
            if (overlaps(rect, { x: q.x - 16, y: q.y - 16, w: 32, h: 32 })) cost += COVERS_DOT;
            // A line that runs through another station's dot would seem to lead there.
            if (length > DOT && distanceToSegment(q, p, end) < 12) cost += LINE_THROUGH_CARD;
          }
          for (const [other, there] of at) {
            if (other === id) continue;
            if (best && cost >= best.cost) break;
            const q = dot(other);
            const otherEnd = nearestPoint(there, q);
            if (cutsThrough(p, end, there) || cutsThrough(q, otherEnd, rect)) {
              cost += LINE_THROUGH_CARD;
            }
            if (length > 1 && crosses(p, end, q, otherEnd)) cost += LINES_CROSS;
          }
          if (!best || cost < best.cost) best = { cost, rect };
        }
      }
    }
    // Nowhere fits inside the edges (a card taller than the stage): pin it beside its dot.
    return (
      best ?? {
        cost: 5e6,
        rect: {
          x: Math.min(Math.max(p.x + DOT + 12, EDGE), ground.width - w - EDGE),
          y: Math.min(Math.max(p.y - h / 2, EDGE), ground.height - h - EDGE),
          w,
          h,
        },
      }
    );
  };

  const random = seeded(7);
  let winner: { total: number; at: Map<number, Rect> } | null = null;
  for (let attempt = 0; attempt < attempts; attempt++) {
    const order =
      attempt === 0
        ? first
        : first
            .map((id) => [random(), id] as const)
            .sort((a, b) => a[0] - b[0])
            .map(([, id]) => id);
    const at = new Map<number, Rect>(fixed);
    const costs = new Map<number, number>();
    // Each card is placed again a few times, so early cards make room for later ones,
    // until a pass moves nothing.
    for (let pass = 0; pass < 6; pass++) {
      let moved = false;
      for (const id of order) {
        const best = bestFor(id, at);
        const was = at.get(id);
        if (!was || was.x !== best.rect.x || was.y !== best.rect.y) moved = true;
        at.set(id, best.rect);
        costs.set(id, best.cost);
      }
      if (!moved) break;
    }
    const total = [...costs.values()].reduce((sum, cost) => sum + cost, 0);
    if (!winner || total < winner.total) winner = { total, at };
  }
  return winner?.at ?? new Map<number, Rect>(fixed);
}

/**
 * Whether no two placed cards overlap, none covers anything in `keep`, and none covers
 * another station's dot (when `dots` are given).
 */
export function isClear(
  at: Map<number, Rect>,
  keep: Rect[],
  dots: Map<number, Point> = new Map(),
): boolean {
  const placed = [...at];
  return !placed.some(
    ([id, a], i) =>
      placed.slice(i + 1).some(([, b]) => overlaps(a, b)) ||
      keep.some((kept) => overlaps(a, kept)) ||
      [...dots].some(
        ([station, q]) =>
          station !== id && overlaps(a, { x: q.x - DOT, y: q.y - DOT, w: 2 * DOT, h: 2 * DOT }),
      ),
  );
}

/**
 * How badly a layout falls short of clear: a card on another card or on the page's
 * labels, or off the stage, counts far more than a card on a station's dot, so a crowded
 * hour gives up a dot before it stacks cards.
 */
export function clutter(at: Map<number, Rect>, ground: Ground): number {
  const placed = [...at];
  let total = 0;
  placed.forEach(([id, a], i) => {
    for (const [, b] of placed.slice(i + 1)) if (overlaps(a, b)) total += 1000;
    for (const kept of ground.keep) if (overlaps(a, kept)) total += 1000;
    if (a.x < 0 || a.y < 0 || a.x + a.w > ground.width || a.y + a.h > ground.height) total += 1000;
    for (const [station, q] of ground.dots) {
      if (station !== id && overlaps(a, { x: q.x - DOT, y: q.y - DOT, w: 2 * DOT, h: 2 * DOT })) {
        total += 1;
      }
    }
  });
  return total;
}
