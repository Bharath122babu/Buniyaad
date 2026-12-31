import type { OfficeLayout } from "../state/layout";
import { segmentHits } from "../player/interaction";
import type { SceneBus } from "./bus";
import { respawnActor } from "../state/motion";

// Live coordinates avoid sending a message to an empty desk. Only the mounted office registers.
const scenes = new WeakMap<OfficeLayout,SceneBus>();
export function attachRoom(layout:OfficeLayout,bus:SceneBus){
  scenes.set(layout,bus);
  return ()=>{if(scenes.get(layout)===bus) scenes.delete(layout)};
}
export function recipient(layout:OfficeLayout|null, target:string|null, nearest=false){
 if(!layout)return null;
 const bus=scenes.get(layout);
 if(!bus)return null;
 const p=bus.player;
 let best=3, chosen:string|null=null;
 for(const [name,a] of bus.actors){
   if(name.includes("#")||(!nearest && name!==target))continue;
   const d=Math.hypot(a.x-p.x,a.z-p.z);
   if(d>best||layout.walls.some(w=>segmentHits(p.x,p.z,a.x,a.z,w)))continue;
   best=d;chosen=name;
 }
 return chosen;
}
export function resetBody(layout:OfficeLayout|null,name:string){
 if(!layout)return false;
 const actor=scenes.get(layout)?.actors.get(name);
 if(!actor)return false;
 respawnActor(actor,layout);return true;
}
