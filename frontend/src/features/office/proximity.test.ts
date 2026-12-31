import {expect,it} from "vitest";
import {catalog} from "./__fixtures__/fixtures";
import {buildOfficeLayout} from "./state/layout";
import {createBus} from "./scene/bus";
import {attachRoom,recipient,resetBody} from "./scene/proximity";
it('limits voice to one visible live recipient and closes on unmount',()=>{
 const l=buildOfficeLayout(catalog), bus=createBus(l), release=attachRoom(l,bus);
 const a=bus.actors.get("Backend Builder")!;
 bus.player.x=a.x;bus.player.z=a.z+.2;
 expect(recipient(l,null)).toBeNull();
 expect(recipient(l,null,true)).toBe(a.agent);
 expect(recipient(l,a.agent)).toBe(a.agent);
 bus.player.x=a.x+3.1;expect(recipient(l,a.agent)).toBeNull();
 bus.player.x=a.x;bus.player.z=a.z+1;
 l.walls.push({x1:a.x-.5,x2:a.x+.5,z1:a.z+.45,z2:a.z+.6});
 expect(recipient(l,a.agent)).toBeNull();
 expect(resetBody(l,a.agent)).toBe(true);expect(a.x).toBe(l.door.x);
 release();expect(recipient(l,null,true)).toBeNull();
});
