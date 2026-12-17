const source = require("node:fs").readFileSync(require("node:path").join(__dirname,"../web/map.js"),"utf8");
const {basinOrder,decodeBasinShapes} = require("node:vm").runInNewContext(
  source.slice(source.indexOf("function basinOrder("),source.indexOf("async function json(")) +
  "\n({basinOrder,decodeBasinShapes})");
const camera=(x=0,y=0)=>({getCenter:()=>({lng:x,lat:y}), getBounds:()=>({
  getWest:()=>x-5,getEast:()=>x+5,getNorth:()=>y+2,getSouth:()=>y-2})});
const rect=(w,s,e,n)=>[w,s,e,s,e,n,w,n];
const order=(shapes,c=camera())=>basinOrder(Object.keys(shapes).map(id=>({id})),c,shapes).map(b=>b.id).join(",");
function eq(a,b){if(a!==b) throw Error(a+" != "+b);}
eq(order({far:[[rect(8,0,9,1)]],close:[[rect(-1,2.1,1,3)]],visible:[[rect(4,-3,6,3)]],
          center:[[rect(-10,-10,10,10)]]}),"center,visible,close,far");
eq(order({hole:[[rect(-10,-10,10,10),rect(-6,-4,6,4)]],island:[[rect(8,5,9,6)],[rect(-1,-1,1,1)]]}),"island,hole");
eq(order({a:[[rect(-1,-1,1,1)]],b:[[rect(9,-1,11,1)]]},camera(10)),"b,a");
eq(order({a:[[rect(165,0,166,1)]],b:[[rect(-180,-1,-179,1)]]},camera(179)),"b,a");
eq(order({a:[[rect(1,0,2,1)]],b:[[rect(-1,0,0,1)]]}),"b,a");
eq(basinOrder([{id:"a",bounds:[2,0,3,1]},{id:"b",bounds:[-1,-1,1,1]}],camera(),null)[0].id,"b");
const data={release:"x",rings:{a:[[[100000,100000,100000,0,0,100000]]]}};
eq(decodeBasinShapes(data,"wrong"),null);
eq(decodeBasinShapes(data,"x").a[0][0].join(","),"1,1,2,1,2,2");
