from lamp import *
from itertools import product
# Upper-bound aperture proxies, 0.5 mm two-axis position error.
holes=[('MIC pair',Solid.cylinder(60,.8,.8,60).rotate((0,90,0)).translate((-30,8.3,56.6)))]
for i,(h,l) in enumerate(zip([18.1,20.1,22.1,24.1,26.1,28.1],[2.2,5.6,8.2,3.8,5.6,2.2])):
 holes.append((str(i+1),sidehole(l,1.3,.64,22,29,15.95,66.6-h)))
import csv
with open('alignment.csv','w',newline='') as f:
 w=csv.writer(f);w.writerow(['probe','depth_shift_mm','height_shift_mm','blocked_mm3','min_gap_mm'])
 for name,hole in holes:
  gaps=[]
  for d,h in product([-.5,0,.5],repeat=2):
   target=lean(hole.translate((0,d,h)))
   vol=(body^target).volume();g=target.min_gap(body,3)
   w.writerow([name,d,h,vol,round(g,4)]);gaps.append(g)
   assert vol<.00001
  print('probe',name,min(gaps))
