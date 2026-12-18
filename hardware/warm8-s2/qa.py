from lamp import *
# A full-width section of the crown, pulled back into the local device coordinates.
straight=body.translate((0,-4,-17.1)).rotate((8,0,0)).translate((0,4,16.8))
crown=straight^block(60,32,40,0,10,54)
save(crown.translate((0,0,-34)),'SoundFit')
# Trial window, tapped pilot and head recess. Two pilots for a repeat test.
coupon=block(36,8,17,0,4,8.5)-shell(16.6,11.4,3.25,-1,10,8.5)
for x in (-13,13):
 coupon-=pin(x,-1,8.5,pilot,11)
 coupon-=pin(x,-1,8.5,2.36,2.15)
save(coupon,'TapPort')
# Test retention and access. Tap simulation omits thread-forming interference.
for sign in (-1,1):
 head=pin(sign*19,24.31,8,2.05,1.0)
 shaft=pin(sign*19,16.31,8,1,8)
 clear(lid,head);clear(lid,shaft)
 clear(body,head)
 clear(lid,pin(sign*19,25.31,8,1.8,50))
 head=Solid.cylinder(1,2.05,2.05,40).translate((sign*12.5,13,.12))
 shaft=Solid.cylinder(6,1,1,40).translate((sign*12.5,13,1.12))
 clear(tray,head);clear(tray,shaft)
for i in range(3):
 for k in np.arange(-.7,6,.1):clear(keys[i].translate((0,k*.139173,k*.990268)),body)
for k in np.arange(0,36,.5):
 for item in [host,ad,body,tray]:clear(lid.translate((0,k,0)),item)
 clear(tray.translate((0,-k*.139173101,-k*.9902680687)),ad)
 clear(glass.translate((0,k*.9902680687,-k*.139173101)),body)
print('nominal gaps: glass to body, button to shell, tray to elbow, head to back',glass.min_gap(body,2),keys[1].min_gap(body,2),tray.min_gap(ad,2),host.min_gap(lid,2))
for name,part in [('body',body),('back',lid),('tray',tray),('cap',keys[0]),('crown',crown),('test',coupon)]: print(name,'cc',round(part.volume()/1000,2))
