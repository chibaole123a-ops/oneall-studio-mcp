declare module "flubber" {
  export function interpolate(
    fromShape: string,
    toShape: string,
    opts?: { maxSegmentLength?: number; single?: boolean; string?: boolean },
  ): (t: number) => string;
  export function toCircle(
    fromShape: string,
    x: number,
    y: number,
    r: number,
    opts?: Record<string, unknown>,
  ): (t: number) => string;
  export function fromCircle(
    x: number,
    y: number,
    r: number,
    toShape: string,
    opts?: Record<string, unknown>,
  ): (t: number) => string;
}

declare module "*.css" {
  const styles: Record<string, string>;
  export default styles;
}

declare module "world-atlas/*.json" {
  const topology: Record<string, any>;
  export default topology;
}
