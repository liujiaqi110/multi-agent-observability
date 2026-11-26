import { useEffect, useRef } from "react";
import * as echarts from "echarts";

export function Chip({ v, label }: { v?: string | null; label?: string }) {
  return <span className={`chip s-${v ?? "unset"}`}>{label ?? v ?? "—"}</span>;
}

export function JsonView({ value }: { value: any }) {
  return <pre className="json">{JSON.stringify(value, null, 2)}</pre>;
}

export function ErrorBox({ error }: { error: string | null }) {
  return error ? <div className="err-box">{error}</div> : null;
}

export function Chart({ option, height = 360, onClick }: { option: any; height?: number; onClick?: (p: any) => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const inst = useRef<echarts.ECharts | null>(null);
  useEffect(() => {
    if (!ref.current) return;
    inst.current = echarts.init(ref.current);
    const ro = new ResizeObserver(() => inst.current?.resize());
    ro.observe(ref.current);
    return () => {
      ro.disconnect();
      inst.current?.dispose();
    };
  }, []);
  useEffect(() => {
    inst.current?.setOption(option, true);
    inst.current?.off("click");
    if (onClick) inst.current?.on("click", onClick);
  }, [option, onClick]);
  return <div ref={ref} style={{ width: "100%", height }} />;
}
