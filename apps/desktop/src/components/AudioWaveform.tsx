import React, { useEffect, useRef } from "react";

interface AudioWaveformProps {
  level: number;
  active: boolean;
  speaking: boolean;
}

export const AudioWaveform: React.FC<AudioWaveformProps> = ({ level, active, speaking }) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const phaseRef = useRef(0);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    let rafId = 0;
    const render = () => {
      phaseRef.current += speaking ? 0.18 : active ? 0.12 : 0.03;
      const w = canvas.width;
      const h = canvas.height;
      ctx.clearRect(0, 0, w, h);

      const bars = 28;
      const barWidth = Math.max(2, Math.floor((w - (bars - 1) * 3) / bars));
      const amp = speaking ? 0.72 : Math.max(0.12, Math.min(1.0, level / 70));

      for (let i = 0; i < bars; i++) {
        const norm = i / (bars - 1);
        const env = Math.sin(norm * Math.PI);
        const wave = Math.abs(Math.sin(phaseRef.current + i * 0.45));
        const barH = Math.max(4, Math.floor(h * 0.85 * amp * env * (0.35 + 0.65 * wave)));
        const x = i * (barWidth + 3);
        const y = Math.floor((h - barH) / 2);

        ctx.fillStyle = speaking ? "#a78bfa" : active ? "#22d3ee" : "#334155";
        ctx.beginPath();
        ctx.roundRect(x, y, barWidth, barH, 2);
        ctx.fill();
      }
      rafId = requestAnimationFrame(render);
    };
    rafId = requestAnimationFrame(render);
    return () => cancelAnimationFrame(rafId);
  }, [level, active, speaking]);

  return <canvas ref={canvasRef} width={280} height={38} className="w-full h-9 rounded-lg bg-slate-950/70 border border-slate-800/80 px-2" />;
};

export function encodePcm16Wav(samples: Float32Array, sampleRate: number): Blob {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const writeStr = (off: number, str: string) => {
    for (let i = 0; i < str.length; i++) view.setUint8(off + i, str.charCodeAt(i));
  };
  writeStr(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, "data");
  view.setUint32(40, samples.length * 2, true);
  let offset = 44;
  for (let i = 0; i < samples.length; i++, offset += 2) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buffer], { type: "audio/wav" });
}
