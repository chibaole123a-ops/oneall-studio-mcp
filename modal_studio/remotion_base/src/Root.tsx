import React from "react";
import { Composition } from "remotion";
import { StudioScene, type StudioSceneProps } from "./StudioScene";

export const RemotionRoot: React.FC = () => {
  return (
    <Composition
      id="StudioScene"
      component={StudioScene}
      durationInFrames={90}
      fps={30}
      width={540}
      height={960}
      defaultProps={{
        width: 540,
        height: 960,
        fps: 30,
        durationInFrames: 90,
        scene: {
          id: "scene_01",
          headline: "OneAll Cloud Video Studio",
        },
      }}
      calculateMetadata={({ props }) => {
        const typed = props as StudioSceneProps;
        return {
          width: Math.max(120, Number(typed.width ?? 540)),
          height: Math.max(120, Number(typed.height ?? 960)),
          fps: Math.max(1, Number(typed.fps ?? 30)),
          durationInFrames: Math.max(1, Number(typed.durationInFrames ?? 90)),
        };
      }}
    />
  );
};
