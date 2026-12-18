from pathlib import Path
import sys, json, struct, collections,base64
import numpy as np
cfg=json.loads(Path("fit.json").read_text(encoding="utf-8-sig"))
axis=cfg["male_axis_from_end"];gap=cfg["shoulder_gap"]
nose=8.6-axis
floor=20.6-gap-8.2
pilot=cfg["pilot_diameter"]/2
assert 3.8<nose<6.8 and 0<=gap<2.8 and .74<pilot<.96

from manifold3d import Manifold as Solid
# X across, Y towards back, Z up, mm
def block(w,l,h,x,y,z):
 return Solid.cube((w,l,h),True).translate((x,y,z))
def profile(w,h,r,y,z):
 a=np.arange(96)*np.pi/48+np.pi/96
 return np.stack([np.cos(a)*r+np.sign(np.cos(a))*(w/2-r),np.full(96,y),np.sin(a)*r+np.sign(np.sin(a))*(h/2-r)+z],axis=1)
def shell(w,h,r,start,stop,z,front=0,back=0):
 pts=[]
 for y,d,k in [(start,front,1),(stop,back,-1)]:
  for t in np.linspace(0,np.pi/2,19 if d else 1):
   q=d*(1-np.cos(t))
   pts.append(profile(w-2*q,h-2*q,r-q,y+k*d*(1-np.sin(t)),z))
 return Solid.hull_points(np.concatenate(pts))
def pin(x,y,z,r,l):
 return Solid.cylinder(l,r,r,48).rotate((-90,0,0)).translate((x,y,z))
def key(x,extra=0):
 return shell(7.45+extra,7.65+extra,2.925+extra/2,0,3.32 if not extra else 8,0,0,1.18 if not extra else 0).rotate((90,0,0)).translate((x,12.9,66.6+cfg["key_height"]+.2 if not extra else 65))
# Thin bridge joins the two softly radiused volumes behind their shadow gap
body=shell(53.6,53.6,10.5,-1.61,23.1,43.6,3.1)
def lean(o):
 return o.translate((0,-4,-16.8)).rotate((-8,0,0)).translate((0,4,17.1))
body-=shell(46.9,47,6.15,-.32,26,43.6)
body-=shell(44.35,44.35,5.35,-.39,1,43.6)
body-=shell(42.7,42.7,5,-4,1,43.6)
body-=Solid.hull_points(np.concatenate([profile(43.16,43.16,5.23,-1.64,43.6),profile(42.7,42.7,5,-1.42,43.6)]))
keys=[]
for x in [-10,0,10]:
 body-=key(x,1.60)
 body-=block(7,14,1.15,x,18,67.48)
 keys.append(key(x))
# Screen facing viewer: X+ is right. All ports cut BEFORE tilting about X.
body-=Solid.cylinder(60,1.9,1.9,80).rotate((0,90,0)).translate((-30,8.3,56.6))
# side window: rotate +Y extrusion into +X, width becomes depth
def sidehole(w,h,r,x1,x2,dep,z):
 return shell(w,h,r,x1,x2,z).rotate((0,0,-90)).translate((0,dep,0))
body-=sidehole(11,14.6,4.4,21,30,15.95,43.5)
for x in [-13,13]:body+=block(5,18,5,x,11,18.1)
body-=block(18,24,23,0,14,10)
body=lean(body)
keys=list(map(lean,keys))
# A single horizontal lower enclosure split along the inclined upper housing seam
lower=shell(52.6,16.2,5.9,-1.7,25.45,8.1,4.1,2)
lower+=shell(43,5.8,2.8,20.5,39.5,2.9,0,2.7)
lower+=shell(43,6,2.8,.05,24,16.3,.9)
lower-=lean(shell(46.9,47,6.15,-.32,65,43.6))
lower-=shell(19,3.5,1.73,-4,-1.26,8)
for x in range(-8,9,2):lower-=pin(x,-3,8,.45,3.05)
lower-=block(18,23.8,25,0,12.6,11)
lower-=block(34,18.8,3,0,10.6,1)
lower-=lean(shell(16.6,11.4,3.25,20,48,floor+4.1))
for x in (-19,19):
 lower-=pin(x,12,8,pilot,10)
 lower-=pin(x,21,8,1.28,8)
 lower-=pin(x,24.31,8,2.36,18)
splitter=lean(block(100,100,120,0,-26.9,20))
body+=lower^splitter
# removable rear cap. Space for USB-C beneath upper curve
lid=shell(53.6,53.6,10.5,23.1,35,43.6,0,9)
lid-=shell(49.4,49.4,8.6,22,32.9,43.6,0,7)
for x in (-14,14):lid+=block(3,11.3,20,x,28.5,43.6)
depth=nose+19.2
port=floor+4.1
lid-=shell(16.6,11.4,3.25,21,47,port)
lid=lean(lid)+(lower-splitter)
# tray with broad sole and a central support
tray=block(33.1,17.1,2.5,0,11,1.25)
tray+=lean(block(16.8,14.8,floor-2.55,0,12,(floor+1.25)/2))
tray+=lean(block(16,1.2,6,0,nose-1.1,port-2.5))
for x in (-12.5,12.5):
 tray-=Solid.cylinder(5,1.28,1.28,40).translate((x,13,-1))
 tray-=Solid.cylinder(2.12,2.36,2.36,40).translate((x,13,-1))
 body-=Solid.cylinder(10,pilot,pilot,40).translate((x,13,0))
# checks, including adapter and host, separate from print solids
host=shell(46,46,5.8,0,22.5,43.6)
glass=shell(43.3,43.3,5,-.09,.1,43.6)
for x in [-10,0,10]:host+=Solid.cylinder(cfg["key_height"],2.65,2.65,48).translate((x,12.9,66.6))
ad=shell(12.8,8.2,4.05,nose,depth,port)+block(10,4,gap+.3,0,8.6,20.6-(gap+.3)/2)
ad-=shell(9,3.4,1.65,depth-5.3,depth+1,port)
ad+=shell(6.8,.62,.3,depth-5.6,depth-.7,port)
host,glass,ad=map(lean,[host,glass,ad])
def clear(a,b):
 assert (a^b).volume()<.00001, (a^b).bounding_box()
for i,a in enumerate([host,glass,body,lid,tray,ad,*keys]):
 for b in [host,glass,body,lid,tray,ad,*keys][i+1:]:
  if a is host and b is glass:continue
  clear(a,b)
for k in np.arange(0,36,.5):
 clear(host.translate((0,k*.9902680687,-k*.139173101)),body)
 clear(ad.translate((0,-k*.139173101,-k*.9902680687)),body)
 clear(lid.translate((0,k*.9902680687,-k*.139173101)),host)
 clear(tray.translate((0,-k*.139173101,-k*.9902680687)),body)
for w,h in [(12.4,7),(13,8),(14,9)]:
 plug=lean(shell(w,h,2.4,depth,60,port))
 for obj in [lid,body,tray,host]:clear(plug,obj)
 print(w,h,plug.min_gap(lid,4))
def save(obj,name):
 assert len(obj.decompose())==1
 m=obj.to_mesh();tri=m.vert_properties[m.tri_verts,:3]
 edges=collections.Counter()
 with open(name+'.stl','wb') as f:
  f.write(struct.pack('<80sI',b'Lamplight millimetres',len(tri)))
  for a,b,c in tri:
   n=np.cross(b-a,c-a);l=np.linalg.norm(n);assert l>0
   f.write(struct.pack('<12fH',*(n/l),*a,*b,*c,0))
   for v,u in [(a,b),(b,c),(c,a)]:edges[tuple(sorted([tuple(v),tuple(u)]))]+=1
 assert set(edges.values())=={2}
 print(name,len(tri),obj.bounding_box())
for obj,name in [(body,'Shell'),(lid,'Back'),(tray,'Carrier'),(key(0).translate((0,-12.9,-66.8-cfg["key_height"])),'Button')]:save(obj,name)

parts=[]
# The hole patterns on the device proxy are for display only
visual=host
for h,length in zip([18.1,20.1,22.1,24.1,26.1,28.1],[2,5.3,8,3.6,5.3,2]):
 visual-=lean(sidehole(length,1.1,.54,21.8,24,15.95,66.6-h))
visual-=lean(Solid.cylinder(60,.78,.78,48).rotate((0,90,0)).translate((-30,8.3,56.6)))
for o,tag in [(body,0),(lid,1),(tray,2),(ad,3),(visual,4),(glass,5),*[(k,6) for k in keys]]:
 m=o.to_mesh()
 parts.append([tag,m.vert_properties[:,:3].astype(float).round(5).tolist(),m.tri_verts.flatten().tolist()])
src=Path('window.txt').read_text(encoding='utf-8-sig')
icon=base64.b64encode(Path('THINKING.gif').read_bytes()).decode()
Path('view.html').write_text(src.replace('__DATA__',json.dumps(parts,separators=(',',':'))).replace('__ICON__',icon),encoding='utf8')
