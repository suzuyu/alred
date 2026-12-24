import type {Controls,Guide,Result,Options} from "../registry"
import type {createScoreboard} from "./scores"
export declare function mountRunner(host:HTMLElement, options:{
  dark:boolean; skin:number; guide:Guide; settings:Options; player:string;
  scoreTable:ReturnType<typeof createScoreboard>
  onResult:(r:Result)=>void;onError:()=>void;onStart:()=>void
}):Controls
