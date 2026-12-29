declare module "*.css";

declare module "flubber" {
  export function interpolate(
    fromShape: string,
    toShape: string,
    options?: { maxSegmentLength?: number; single?: boolean; string?: boolean },
  ): (t: number) => string;
  export function interpolateAll(
    fromShapes: string[],
    toShapes: string[],
    options?: { maxSegmentLength?: number; single?: boolean; string?: boolean },
  ): (t: number) => string[];
  export function separate(
    fromShape: string,
    toShapes: string[],
    options?: { maxSegmentLength?: number; single?: boolean; string?: boolean },
  ): (t: number) => string[];
  export function combine(
    fromShapes: string[],
    toShape: string,
    options?: { maxSegmentLength?: number; single?: boolean; string?: boolean },
  ): (t: number) => string;
}

declare module "three/examples/jsm/libs/meshopt_decoder.module.js";
