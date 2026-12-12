import zlib, struct, math, sys
N=128; SS=3
def png(path, w, h, rows):
    raw=b"".join(b"\x00"+bytes(r) for r in rows)
    def ch(t,d): c=struct.pack(">I",len(d))+t+d; return c+struct.pack(">I",zlib.crc32(t+d)&0xffffffff)
    open(path,"wb").write(b"\x89PNG\r\n\x1a\n"+ch(b"IHDR",struct.pack(">IIBBBBB",w,h,8,6,0,0,0))+ch(b"IDAT",zlib.compress(raw,9))+ch(b"IEND",b""))
def poly(pts):
    def f(x,y):
        ins=False; n=len(pts); j=n-1
        for i in range(n):
            xi,yi=pts[i]; xj,yj=pts[j]
            if (yi>y)!=(yj>y) and x < (xj-xi)*(y-yi)/(yj-yi)+xi: ins=not ins
            j=i
        return ins
    return f
def rect(x0,y0,x1,y1): return lambda x,y: x0<=x<=x1 and y0<=y<=y1
def rrect(x0,y0,x1,y1,r):
    def f(x,y):
        if not (x0<=x<=x1 and y0<=y<=y1): return False
        cx=min(max(x,x0+r),x1-r); cy=min(max(y,y0+r),y1-r)
        return (x-cx)**2+(y-cy)**2<=r*r
    return f
def circ(cx,cy,r): return lambda x,y:(x-cx)**2+(y-cy)**2<=r*r
def arc(cx,cy,r0,r1,a0,a1):
    def f(x,y):
        d=math.hypot(x-cx,y-cy)
        if not (r0<=d<=r1): return False
        a=math.degrees(math.atan2(y-cy,x-cx))%360
        return (a-a0)%360<=(a1-a0)%360
    return f
def cap(x0,y0,x1,y1,w):
    def f(x,y):
        dx,dy=x1-x0,y1-y0; l2=dx*dx+dy*dy
        t=max(0,min(1,((x-x0)*dx+(y-y0)*dy)/l2)) if l2 else 0
        return (x-(x0+t*dx))**2+(y-(y0+t*dy))**2<=(w/2)**2
    return f
def union(*fs): return lambda x,y: any(f(x,y) for f in fs)
def minus(a,*bs): return lambda x,y: a(x,y) and not any(b(x,y) for b in bs)
def mirror(f): return lambda x,y: f(1-x,y)
def render(f):
    rows=[]
    for j in range(N):
        row=[]
        for i in range(N):
            c=sum(1 for a in range(SS) for b in range(SS) if f((i+(a+.5)/SS)/N,(j+(b+.5)/SS)/N))
            row+= [255,255,255,round(255*c/(SS*SS))]
        rows.append(row)
    return rows
def arrow_on_ring(cx,cy,r,a,size):
    rad=math.radians(a); px,py=cx+r*math.cos(rad),cy+r*math.sin(rad)
    tx,ty=-math.sin(rad),math.cos(rad); nx,ny=math.cos(rad),math.sin(rad)
    return poly([(px+tx*size*1.2,py+ty*size*1.2),(px+nx*size,py+ny*size),(px-nx*size,py-ny*size)])
prev=union(rect(.2,.24,.29,.76),poly([(.78,.22),(.78,.78),(.33,.5)]))
sp=lambda cx: poly([(cx-.22,.4),(cx-.02,.4),(cx+.2,.2),(cx+.2,.8),(cx-.02,.6),(cx-.22,.6)])
icons={
 "iw_prev":prev,
 "iw_next":mirror(prev),
 "iw_playpause":union(poly([(.08,.2),(.08,.8),(.5,.5)]),rect(.6,.22,.72,.78),rect(.8,.22,.92,.78)),
 "iw_stop":rrect(.24,.24,.76,.76,.07),
 "iw_loop":union(arc(.5,.5,.25,.35,40,335),arrow_on_ring(.5,.5,.30,335,.13)),
 "iw_shuffle":union(cap(.1,.3,.74,.7,.085),cap(.1,.7,.74,.3,.085),poly([(.93,.7),(.72,.54),(.72,.86)]),poly([(.93,.3),(.72,.14),(.72,.46)])),
 "iw_voldown":union(sp(.36),arc(.52,.5,.2,.29,-50,50)),
 "iw_volup":union(sp(.30),arc(.47,.5,.2,.29,-50,50),arc(.47,.5,.36,.45,-50,50)),
 "iw_dice":minus(rrect(.14,.14,.86,.86,.15),*[circ(x,y,.068) for x,y in [(.33,.33),(.67,.33),(.5,.5),(.33,.67),(.67,.67)]]),
 "iw_queue":union(cap(.34,.3,.86,.3,.09),cap(.34,.5,.86,.5,.09),cap(.34,.7,.86,.7,.09),circ(.16,.3,.055),circ(.16,.5,.055),circ(.16,.7,.055)),
}
sheet=[[0]*0 for _ in range(N+16)]
names=list(icons)
W=len(names)*(N+16)
sheet=[[]for _ in range(N+16)]
for k in sheet: pass
tiles=[]
for n in names:
    r=render(icons[n]); png(f"assets/emojis/{n}.png",N,N,r); tiles.append(r)
H=N+16
rows=[]
for y in range(H):
    row=[]
    for t in tiles:
        for x in range(N+16):
            yy,xx=y-8,x-8
            if 0<=yy<N and 0<=xx<N:
                p=t[yy][xx*4:xx*4+4]; a=p[3]/255
                row+=[round(88*(1-a)+255*a),round(101*(1-a)+255*a),round(242*(1-a)+255*a),255]
            else: row+=[88,101,242,255]
    rows.append(row)
png("assets/emoji-sheet.png",W,H,rows)
