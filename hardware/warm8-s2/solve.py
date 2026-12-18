import cv2,numpy as np
obj=np.array([[4.5,6,0],[41.5,6,0],[4.5,40,0],[41.5,40,0],[23,46,13.9],[0,10,14.2]],float)
img=np.array([[120,388],[376,62],[556,566],[800,228],[746,556],[140,586]],float)+[340,175]
uv=np.array([[140,586],[241,558],[267,568],[293,578],[318,588],[343,598],[369,610],[293,540],[293,616],[515,630]],float)+[340,175]
def calc(f,n):
 K=np.array([[f,0,800],[0,f,600],[0,0,1.]],float)
 _,rot,t=cv2.solvePnP(obj[:n],img[:n],K,None,flags=cv2.SOLVEPNP_SQPNP)
 rot,t=cv2.solvePnPRefineLM(obj[:n],img[:n],K,None,rot,t)
 err=cv2.projectPoints(obj,rot,t,K,None)[0][:,0]-img
 R=cv2.Rodrigues(rot)[0];H=K@np.column_stack([R[:,1:],t])
 a=cv2.perspectiveTransform(uv[None],np.linalg.inv(H))[0];a[:,1]=22.5-a[:,1]
 return np.linalg.norm(err),a,err
for n in [4,5,6]:
 score,f=min((calc(f,n)[0],f) for f in range(1100,11000,25))
 _,a,err=calc(f,n);print(n,f,score,err.round(2),a.round(2))
