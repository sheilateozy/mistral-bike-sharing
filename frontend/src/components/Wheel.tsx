/** A small bicycle wheel: rim, eight spokes, hub. The page's one recurring mark. */
export function Wheel({
  size,
  spinning = false,
  color = "currentColor",
}: {
  size: number;
  spinning?: boolean;
  color?: string;
}) {
  const spokes = [0, 45, 90, 135];
  return (
    <svg width={size} height={size} viewBox="-12 -12 24 24" aria-hidden="true">
      <g className={spinning ? "spinner" : undefined}>
        <circle r="10" fill="none" stroke={color} strokeWidth="1.8" />
        {spokes.map((angle) => (
          <line
            key={angle}
            x1="0"
            y1="-10"
            x2="0"
            y2="10"
            stroke={color}
            strokeWidth="0.8"
            transform={`rotate(${angle})`}
          />
        ))}
        <circle r="2.2" fill={color} />
      </g>
    </svg>
  );
}
