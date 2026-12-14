import sys,time,json; sys.path.insert(0, __import__('os').path.join(__import__('os').path.dirname(__file__), '..'))
from proteus_mcp import server
t=time.time()
print(server.proteus_new(sys.argv[1] if len(sys.argv) > 1 else 'full_subtractor/full_subtractor.pdsprj')['title'])
gens=[("A",250,1200),("B",500,600),("CI","1k",0)]
parts=[{"item":"DCLOCK","x":-3500,"y":y,"kind":"generator","fields":{"Generator Name":n,"Frequency (Hz)":str(f)}} for n,f,y in gens]
parts+=[{"item":"74LS86","x":-1600,"y":1600},{"item":"74LS86","x":-400,"y":1600},
 {"item":"74LS04","x":-2000,"y":600},
 {"item":"74LS00","x":-800,"y":800},{"item":"74LS00","x":-800,"y":100},{"item":"74LS00","x":-800,"y":-600},
 {"item":"74LS10","x":600,"y":200},
 {"item":"LOGIC ANALYSER","x":2700,"y":300,"kind":"instrument"}]
wires=[[[-3500,y],[-3100,y]] for _,_,y in gens]
L=lambda t,n:{"target":t,"name":n}
labels=[L([-3300,y],n) for n,_,y in gens]+[
 L("U1:A.A","A"),L("U1:A.B","B"),L("U1:A.Y","X1"),L("U1:B.A","X1"),L("U1:B.B","CI"),L("U1:B.Y","D"),
 L("U2:A.A","A"),L("U2:A.Y","AN"),
 L("U3:A.A","AN"),L("U3:A.B","B"),L("U3:A.Y","N1"),
 L("U3:B.A","AN"),L("U3:B.B","CI"),L("U3:B.Y","N2"),
 L("U3:C.A","B"),L("U3:C.B","CI"),L("U3:C.Y","N3"),
 L("U4:A.A","N1"),L("U4:A.B","N2"),L("U4:A.C","N3"),L("U4:A.Y","BO"),
 L("LOGIC ANALYSER.A0","A"),L("LOGIC ANALYSER.A1","B"),L("LOGIC ANALYSER.A2","CI"),L("LOGIC ANALYSER.A3","D"),L("LOGIC ANALYSER.A4","BO")]
r=server.proteus_build(parts=parts,wires=wires,labels=labels)
print('err',r.get('error'),r.get('trace'))
print(json.dumps(r.get('nets'),ensure_ascii=False))
print([ (p['ref'],p['device'],p['xy']) for p in r.get('parts',[])])
print('build',time.time()-t)
