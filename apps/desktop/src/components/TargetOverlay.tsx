import React, { useEffect, useState } from "react";

interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
  label?: string;
}

export const TargetOverlay: React.FC = () => {
  const [box, setBox] = useState<Box | null>(null);

  useEffect(() => {
    const unbind = (window as any).rallyDesktop?.onOverlayTarget?.((b: Box) => {
      setBox(b);
      setTimeout(() => setBox(null), 2000);
    });
    return () => {
      if (unbind) unbind();
    };
  }, []);

  if (!box) return null;

  return (
    <div className="fixed inset-0 pointer-events-none">
      <div
        style={{ left: box.x, top: box.y, width: Math.max(40, box.width), height: Math.max(24, box.height) }}
        className="absolute border-2 border-cyan-400 rounded-md shadow-[0_0_24px_rgba(34,211,238,0.65)] bg-cyan-400/10 transition-all duration-150"
      >
        {box.label && (
          <div className="absolute -top-6 left-0 bg-slate-950/95 border border-cyan-400 text-cyan-300 text-[10px] font-mono px-2 py-0.5 rounded whitespace-nowrap">
            RALLY Target: {box.label}
          </div>
        )}
      </div>
    </div>
  );
};
