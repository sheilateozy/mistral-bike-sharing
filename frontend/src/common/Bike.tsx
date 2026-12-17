/** One wheel of the bicycle: rim, eight spokes, hub, turning about its own centre. */
function BikeWheel({ x }: { x: number }) {
  return (
    <g transform={`translate(${x} 6)`}>
      <g className="bike-wheel">
        <circle r="9" fill="none" stroke="currentColor" strokeWidth="1.6" />
        {[0, 45, 90, 135].map((angle) => (
          <line
            key={angle}
            y1="-9"
            y2="9"
            stroke="currentColor"
            strokeWidth="0.7"
            transform={`rotate(${angle})`}
          />
        ))}
        <circle r="1.6" fill="currentColor" />
      </g>
    </g>
  );
}

/**
 * A whole bicycle in the page's line style: frame, saddle, handlebar and two wheels whose
 * spokes turn. The page's loading mark.
 */
export function Bike({ size }: { size: number }) {
  return (
    <svg
      className="bike"
      width={size}
      height={size * 0.62}
      viewBox="-26 -16 52 32"
      aria-hidden="true"
    >
      <BikeWheel x={-14} />
      <BikeWheel x={14} />
      <g
        fill="none"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        {/* Chain stay, seat tube, seat stay, top tube, down tube, fork. */}
        <path d="M-14 6 L-1 6 L-6 -6 Z M-6 -6 L9 -6 L-1 6 M9 -6 L14 6" />
        {/* Saddle and handlebar. */}
        <path d="M-9.5 -8.5 H-3 M-6 -6 L-6.4 -8.5 M9 -6 L7.8 -10.5 H11.5" />
      </g>
    </svg>
  );
}
