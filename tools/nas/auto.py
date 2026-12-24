#!/usr/bin/env python3
"""Carga automática de recibos de compra al inventario de Caja Panda.

  python3 auto.py buscar "chile guajillo" "canela"     -> productos parecidos del catálogo (id, código, precio, costo)
  python3 auto.py procesar ID lectura.json             -> ensayo: dice qué haría con cada renglón, NO cambia nada
  python3 auto.py procesar ID lectura.json --aplicar   -> lo carga al inventario
  python3 auto.py deshacer ID                          -> revierte una carga automática

lectura.json:
{"tickets":[{"proveedor":"…","fecha":"DD/MM/AAAA","folio":"…","total":1047.5,"descuento":0,"cortado":false,
  "lineas":[{"texto":"507349 BEB AMPER 473 MLL","codigo":"507349","cant":2,"precio":16.5,"importe":33.0,"piezas":1,
             "pid":null,"nombre":"Amper 473 ml","categoria":"Bebidas energéticas","granel":false,"precioSugerido":22,"nota":""}]}],
 "avisos":["…"]}
  cant/precio/importe: tal como vienen en el ticket. piezas: cuántas unidades de venta trae cada una (exhibidor de 30 = 30;
  null si no se sabe). codigo: los dígitos del código que imprime el ticket (completo o los últimos 6). pid: solo si es seguro.
"""
import datetime as dt, difflib, json, math, os, random, re, statistics, string, sys, time, unicodedata
import compras as C

AQUI = os.path.dirname(os.path.abspath(__file__))
CARGAS = os.path.join(AQUI, "cargas")
UID = "claude-nas"
NOTA = "Recibo de compra"
MARGEN = {"Coca": .20, "Aga": .25, "Cigarros": .15, "Bimbo": .22, "Marinela": .22, "Barcel": .25, "Sabritas": .25, "Gamesa": .25,
          "Lala": .20, "León": .20, "Danone": .22, "Limpieza": .35, "Jabones": .35, "Higiene": .35, "Dulces": .40, "Pastillas": .50}

r2 = lambda x: round(float(x) + 1e-9, 2)
r3 = lambda x: round(float(x) + 1e-9, 3)
nid = lambda: "".join(random.choice(string.ascii_letters + string.digits) for _ in range(20))
dig = lambda s: re.sub(r"\D", "", str(s or ""))


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9. ]", " ", s)).strip()


VACIAS = {"de", "la", "el", "los", "con", "sabor", "a", "y", "en", "g", "gr", "grs", "ml", "mll", "l", "lt", "lts", "kg", "kgs", "pz", "pzs", "p", "c", "s"}
toks = lambda s: {t for t in re.findall(r"[a-z]+|\d+(?:\.\d+)?", norm(s)) if t not in VACIAS}


def parecido(a, b):
    A, B = toks(a), toks(b)
    if not A or not B:
        return 0.0
    hit = sum(max((1.0 if x == y else (.85 if min(len(x), len(y)) >= 4 and difflib.SequenceMatcher(None, x, y).ratio() > .8 else 0)) for y in B) for x in A)
    return round(hit / max(len(A), 1) * .7 + hit / max(len(B), 1) * .3, 3)


def redondear(p):
    return float(math.ceil(p - .001)) if p > 20 else math.ceil(p * 2 - .001) / 2


class Catalogo:
    def __init__(self):
        self.P = {p["id"]: p for p in C.listar("productos")}
        self.por_cod, self.por6 = {}, {}
        for p in self.P.values():
            cods = [p.get("codigo")] + (p.get("codigos") if isinstance(p.get("codigos"), list) else [])
            for c in cods:
                c = dig(c)
                if len(c) >= 8:
                    self.por_cod[c.lstrip("0")] = p["id"]
                    self.por6.setdefault(c[-6:], set()).add(p["id"])
            if p.get("cod6"):
                self.por6.setdefault(p["cod6"], set()).add(p["id"])
        m = {}
        for p in self.P.values():
            c, v = p.get("costo") or 0, p.get("precio") or 0
            if c > 0 and v > c:
                m.setdefault(p.get("categoria") or "", []).append(v / c - 1)
        self.cats = {p.get("categoria") for p in self.P.values() if p.get("categoria")}
        self.margen = {k: MARGEN.get(k) or (min(.45, max(.2, statistics.median(v))) if len(v) >= 3 else .30) for k, v in m.items()}

    def m(self, cat):
        return self.margen.get(cat or "", MARGEN.get(cat, .30))

    def candidatos(self, texto, n=4):
        l = sorted(((parecido(texto, p.get("nombre")), p) for p in self.P.values()), key=lambda x: -x[0])[:n]
        return [(s, p) for s, p in l if s >= .3]


def memoria(recibos):
    """Lo que ya se empató antes (a mano en la app o solo): código/texto del ticket -> (pid, piezas por unidad)."""
    M = {}
    for r in sorted(recibos, key=lambda x: x.get("ts") or 0):
        for a in (r.get("aplicadoParcial") or []) + (r.get("aplicado") or []):
            if not a.get("pid"):
                continue
            pz = None
            if a.get("ticketCant") and a.get("cant"):
                q = float(a["cant"]) / float(a["ticketCant"])
                pz = q if q >= 1 else None
            for k in ({"c" + dig(a.get("codigo"))[-6:]} if len(dig(a.get("codigo"))) >= 6 else set()) | ({"t" + norm(a["texto"])} if a.get("texto") else set()):
                M[k] = (a["pid"], pz)
    return M


def fecha(s):
    try:
        return dt.datetime.strptime(str(s).strip()[:10], "%d/%m/%Y").replace(tzinfo=C.TZ)
    except Exception:
        return None


def ya_cargado(movs, pid, desde, cant):
    """Piezas que alguien ya sumó a mano de este producto desde el día de la compra."""
    alta = sum(m.get("cant") or 0 for m in movs if m.get("pid") == pid and m.get("tipo") == "alta" and m["ts"] >= desde and NOTA not in (m.get("nota") or ""))
    aj = sum(m.get("cant") or 0 for m in movs if m.get("pid") == pid and m.get("tipo") in ("ajuste", "entrada") and m["ts"] >= desde
             and (m.get("cant") or 0) > 0 and NOTA not in (m.get("nota") or ""))
    if alta > 0:
        return min(cant, alta + aj)
    return cant if aj >= cant - .001 and aj > 0 else 0


def precio_nuevo(cat, p, costo):
    """(precio, aviso). Solo sube cuando el costo se comió la ganancia; nunca baja solo."""
    act, ant = float(p.get("precio") or 0), float(p.get("costo") or 0)
    meta = cat.m(p.get("categoria"))
    if act <= 0:
        return redondear(costo * (1 + meta)), "no tenía precio"
    mk, piso = act / costo - 1, min(meta, .18) * .85
    prev = act / ant - 1 if 0 < ant < act else None
    if prev is not None and costo > ant * 1.01 and mk < prev * .85:
        quiere = redondear(costo * (1 + min(prev, .5)))
    elif mk < piso:
        quiere = redondear(costo * (1 + min(meta, .30)))
    else:
        return act, ""
    if quiere <= act:
        return act, ""
    tope = act + (2 if p.get("categoria") == "Coca" else max(2, act * .15))
    if quiere > tope:
        return redondear(math.floor(tope * 2) / 2), f"el costo pide ${quiere:g}; se subió solo hasta el tope"
    return quiere, ""


def planear(rid, lec):
    cat = Catalogo()
    recibos = C.listar("recibos")
    rec = next((r for r in recibos if r["id"] == rid), None)
    if not rec:
        sys.exit("No existe el recibo " + rid)
    M = memoria([r for r in recibos if r["id"] != rid])
    sub = dt.datetime.fromtimestamp((rec.get("ts") or time.time() * 1000) / 1000, C.TZ)
    movs = C.consulta("movimientos", "ts", "GREATER_THAN_OR_EQUAL", int((sub - dt.timedelta(days=12)).timestamp() * 1000))
    plan, avisos, tks = [], list(lec.get("avisos") or []), []
    for t in lec["tickets"]:
        L = t.get("lineas") or []
        f = fecha(t.get("fecha")) or sub
        folio = dig(t.get("folio")) or norm(t.get("folio"))
        suma = r2(sum(float(l.get("importe") or 0) for l in L))
        desc = float(t.get("descuento") or 0)
        tot = float(t.get("total") or 0)
        if desc and tot and abs(suma - tot) <= max(2, tot * .01):
            desc = 0  # los importes ya traían el descuento
        prov = t.get("proveedor") or "Proveedor"
        if t.get("cortado"):
            avisos.append(f"{prov}: la foto no trae el final del ticket. Falta una foto de la parte de abajo, donde sale el total.")
        elif tot and abs(suma - desc - tot) > max(2, tot * .01):
            avisos.append(f"{prov}: los renglones suman ${suma - desc:,.2f} y el ticket dice ${tot:,.2f}. Puede faltar un renglón o una foto.")
        vieja = (sub - f).days > 8
        if vieja:
            avisos.append(f"{prov}: el ticket es del {t.get('fecha')}, de hace más de una semana. Se deja para revisar por si ya se había cargado.")
        # recibos anteriores del mismo ticket
        mismos, firmas = [], set()
        fr = [f"{dig(l.get('codigo'))[-6:] or norm(l.get('texto'))}|{float(l.get('cant') or 0):g}|{float(l.get('importe') or 0):.2f}" for l in L]
        for r in recibos:
            if r["id"] == rid:
                continue
            for x in r.get("ticketsLeidos") or []:
                igual_folio = folio and x.get("folio") == folio
                igual_total = tot and abs(float(x.get("total") or 0) - tot) < .5 and x.get("fecha") == t.get("fecha")
                # pedazo del mismo ticket sin folio a la vista: se reconoce porque comparte renglones
                sin_folio = (not folio or not x.get("folio")) and abs((rec.get("ts") or 0) - (r.get("ts") or 0)) < 5 * 864e5 \
                    and len(set(fr) & set(x.get("firmas") or [])) >= 2
                if igual_folio or igual_total or sin_folio:
                    mismos.append(r["id"]); firmas |= set(x.get("firmas") or [])
            pr = r.get("propuesta") or {}
            if not r.get("ticketsLeidos") and tot and pr.get("fecha") == t.get("fecha") and abs(float(pr.get("total") or 0) - tot) < .5:
                mismos.append(r["id"]); firmas.add("*")
        for l, firma in zip(L, fr):
            tc, pz = float(l.get("cant") or 0), l.get("piezas", 1)
            imp, pu = float(l.get("importe") or 0), float(l.get("precio") or 0)
            cod, txt = dig(l.get("codigo")), str(l.get("texto") or "")
            x = dict(texto=txt, codigo=cod, ticketCant=tc, nombre=l.get("nombre") or txt, categoria=l.get("categoria") or "", granel=bool(l.get("granel")),
                     nota=l.get("nota") or "", prov=prov, sug=float(l.get("precioSugerido") or 0), pid=None, accion="", porque="")
            plan.append(x)
            if firma in firmas or "*" in firmas:
                x.update(accion="repetida", porque="ya se cargó con otro recibo del mismo ticket"); continue
            # empate
            por, pid = "", None
            c6 = cat.por6.get(cod[-6:], set()) if len(cod) >= 6 else set()
            if len(cod) >= 8 and cod.lstrip("0") in cat.por_cod:
                pid, por = cat.por_cod[cod.lstrip("0")], "código"
            elif len(c6) == 1:
                pid, por = next(iter(c6)), "código"
            else:
                m = M.get("c" + cod[-6:]) if len(cod) >= 6 else None
                m = m or M.get("t" + norm(txt))
                if m and m[0] in cat.P:
                    pid, por = m[0], "ya se había empatado antes"
            if l.get("pid") and l["pid"] in cat.P:
                if pid and pid != l["pid"] and por == "código":
                    x.update(accion="revisar", pid=None, porque=f"el código es de '{cat.P[pid]['nombre']}' pero por nombre parece '{cat.P[l['pid']]['nombre']}'")
                elif not pid:
                    pid, por = l["pid"], "nombre"
            mm = M.get("c" + cod[-6:]) if len(cod) >= 6 else M.get("t" + norm(txt))
            if pz is None and mm and mm[1]:
                pz = mm[1]
            x["cant"] = r3(tc * float(pz or 1))
            neto = imp * (1 - desc / suma) if suma and desc else imp
            x["costo"] = r2(neto / x["cant"]) if x["cant"] else 0
            if x["accion"]:
                continue
            if vieja:
                x.update(accion="revisar", pid=pid, porque="ticket de hace más de una semana"); continue
            if tc <= 0 or imp <= 0 or (pu and abs(tc * pu - imp) > max(.6, imp * .012)):
                x.update(accion="revisar", pid=pid, porque="la cantidad por el precio no da el importe del ticket"); continue
            if pz is None:
                x.update(accion="revisar", pid=pid, porque="no dice cuántas piezas trae el paquete"); continue
            if not pid:
                cs = cat.candidatos(x["nombre"], 3)
                x["candidatos"] = [f"{p['id']} {p['nombre']} (${p.get('precio')}) {s}" for s, p in cs]
                if l.get("nuevo") is False:
                    x.update(accion="revisar", porque=l.get("nota") or "no se sabe a qué producto corresponde"); continue
                if cs and cs[0][0] >= .8 and not l.get("nuevo"):
                    x.update(accion="revisar", porque=f"se parece a '{cs[0][1]['nombre']}' pero no es seguro"); continue
                if not l.get("nombre") or (len(cod) < 6 and not l.get("nuevo")):
                    x.update(accion="revisar", porque="no está en el inventario"); continue
                if x["categoria"] not in cat.cats:
                    x["categoria"] = "Abarrotes"
                s = x["sug"]
                x["precio"] = s if x["costo"] * 1.15 <= s <= x["costo"] * 1.7 else redondear(x["costo"] * (1 + cat.m(x["categoria"])))
                x.update(accion="alta", porque="producto nuevo"); continue
            p = cat.P[pid]
            x.update(pid=pid, nombre=p["nombre"], por=por)
            act, ant, c = float(p.get("precio") or 0), float(p.get("costo") or 0), x["costo"]
            bien_ant = 0 < ant < act if act else ant > 0
            if bien_ant and not (.6 <= c / ant <= 1.5):
                x.update(accion="revisar", porque=f"costaba ${ant:g} y ahora sale a ${c:g}: puede que la unidad sea otra (caja o pieza)"); continue
            if not bien_ant and act and not (.28 <= c / act <= 1.0):
                x.update(accion="revisar", porque=f"sale a ${c:g} y lo vendes en ${act:g}: puede que la unidad sea otra o el precio esté mal"); continue
            x["precio"], av = precio_nuevo(cat, p, c)
            if x["precio"] != act:
                avisos.append(f"Precio: {p['nombre']} ${act:g} → ${x['precio']:g} (cuesta ${c:g})" + (f"; {av}" if av else ""))
            ya = ya_cargado(movs, pid, int(f.replace(hour=0, minute=0).timestamp() * 1000), x["cant"])
            x["sumar"] = r3(x["cant"] - ya)
            x.update(accion="cargar", porque=f"por {por}" + (f"; {ya:g} ya se habían sumado a mano" if ya else ""))
        tks.append(dict(proveedor=prov, fecha=t.get("fecha") or "", folio=folio, total=tot or r2(suma - desc), firmas=fr))
        if mismos and all(x["accion"] == "repetida" for x in plan[-len(L):] if L):
            avisos.append(f"{prov}: este ticket ya se había subido; no se volvió a sumar.")
    # mismo producto en dos renglones: una sola carga
    juntos = {}
    for x in plan:
        if x["accion"] != "cargar":
            continue
        j = juntos.get(x["pid"])
        if j:
            tot_c = j["cant"] + x["cant"]
            j["costo"] = r2((j["costo"] * j["cant"] + x["costo"] * x["cant"]) / tot_c)
            j["cant"], j["sumar"] = r3(tot_c), r3(j["sumar"] + x["sumar"])
            j["texto"] += " + " + x["texto"]; j["ticketCant"] += x["ticketCant"]
            x.update(accion="junta", porque="se sumó con el otro renglón del mismo producto")
        else:
            juntos[x["pid"]] = x
    return cat, rec, plan, avisos, tks


def mostrar(plan, avisos):
    for k, t in (("cargar", "SE CARGAN"), ("alta", "PRODUCTOS NUEVOS"), ("revisar", "QUEDAN PARA REVISAR EN LA APP"), ("repetida", "REPETIDOS, NO SE SUMAN"), ("junta", "JUNTADOS")):
        l = [x for x in plan if x["accion"] == k]
        if not l:
            continue
        print(f"\n== {t} ({len(l)})")
        for x in l:
            print(f"  {x['nombre'][:46]:46} cant {x.get('sumar', x.get('cant', x['ticketCant'])):g}  costo ${x.get('costo', 0):g}  precio ${x.get('precio') or 0:g}  | {x['porque']} | {x['texto'][:48]}")
            for c in x.get("candidatos") or []:
                print("        ¿? ", c)
    print("\nAVISOS:", *(["  - " + a for a in avisos] or ["  ninguno"]), sep="\n")


def ruta(p):
    return f"projects/{C.PROYECTO}/databases/(default)/documents/{p}"


def commit(writes):
    r = C.requests.post(f"{C.BASE}:commit", headers=C.H(), json={"writes": writes}, timeout=90)
    if not r.ok:
        raise SystemExit("NO SE APLICÓ NADA: " + r.text[:600])


def w_set(p, d, nuevo=True):
    w = {"update": {"name": ruta(p), "fields": {k: C.a_fs(v) for k, v in d.items()}}}
    if nuevo:
        w["currentDocument"] = {"exists": False}
    return w


def w_upd(p, d, suma=None, cuando=None):
    w = {"update": {"name": ruta(p), "fields": {k: C.a_fs(v) for k, v in d.items()}}, "updateMask": {"fieldPaths": list(d)},
         "currentDocument": {"updateTime": cuando} if cuando else {"exists": True}}
    if suma:
        w["updateTransforms"] = [{"fieldPath": "stock", "increment": C.a_fs(int(suma) if float(suma).is_integer() else float(suma))}]
    return w


def aplicar(rid, lec, cat, rec, plan, avisos, tks):
    raw = C.requests.get(f"{C.BASE}/recibos/{rid}", headers=C.H(), timeout=60)
    raw.raise_for_status()
    cuando = raw.json()["updateTime"]
    est = C.doc_py(raw.json()).get("estado")
    if est not in ("pendiente", "en_nas") or rec.get("auto"):
        sys.exit(f"El recibo está en '{est}'; no se vuelve a cargar.")
    now = int(time.time() * 1000)
    W, hecho, resp, altas = [], [], [], []
    for x in plan:
        base = {"cant": 0.0, "costo": float(x.get("costo") or 0), "precio": float(x.get("precio") or 0), "texto": x["texto"], "codigo": x["codigo"],
                "ticketCant": float(x["ticketCant"]), "nombre": x["nombre"]}
        if x["accion"] == "alta":
            pid = nid()
            c = x["codigo"]
            q = int(x["cant"]) if float(x["cant"]).is_integer() else x["cant"]
            d = dict(nombre=x["nombre"], codigo=c if len(c) >= 12 else "", cod6=c[-6:] if len(c) >= 6 else "", precio=float(x["precio"]), costo=float(x["costo"]), stock=q,
                     minimo=1 if x["granel"] else 3, categoria=x["categoria"], actualizado=now, creado=now, foto="", rapido=False, suelto=False,
                     granel=x["granel"], proveedorId="", caducidad="", altaAuto=True)
            W += [w_set(f"productos/{pid}", d), w_set(f"movimientos/{nid()}", dict(tipo="alta", pid=pid, nombre=x["nombre"], cant=q, antes=0, despues=q, nota=NOTA + " (producto nuevo)", ts=now, uid=UID)),
                  w_set(f"precios/{nid()}", dict(pid=pid, nombre=x["nombre"], proveedorId="", costo=float(x["costo"]), antes=0.0, ts=now, uid=UID, origen=NOTA))]
            hecho.append({**base, "pid": pid, "cant": float(x["cant"]), "alta": True}); altas.append(x["nombre"])
            resp.append(dict(pid=pid, alta=True, cant=x["cant"]))
        elif x["accion"] == "cargar":
            p = cat.P[x["pid"]]
            u = {"actualizado": now}
            ac = float(p.get("costo") or 0)
            if x["costo"] > 0 and abs(x["costo"] - ac) > .009:
                u["costo"] = float(x["costo"])
                W.append(w_set(f"precios/{nid()}", dict(pid=p["id"], nombre=p["nombre"], proveedorId=p.get("proveedorId") or "", costo=float(x["costo"]), antes=ac, ts=now, uid=UID, origen=NOTA)))
            if abs(x["precio"] - float(p.get("precio") or 0)) > .009:
                u["precio"] = float(x["precio"])
            s = x["sumar"]
            W.append(w_upd(f"productos/{p['id']}", u, s))
            if s:
                st = float(p.get("stock") or 0)
                W.append(w_set(f"movimientos/{nid()}", dict(tipo="entrada", pid=p["id"], nombre=p["nombre"], cant=s, antes=r3(st), despues=r3(st + s), nota=NOTA + " · " + x["prov"][:40], ts=now, uid=UID)))
            hecho.append({**base, "pid": p["id"], "cant": float(x["cant"]), "sumado": float(s)})
            resp.append(dict(pid=p["id"], cant=s, antes={k: p.get(k) for k in ("costo", "precio", "stock")}, despues=u))
    rev = [dict(texto=x["texto"], codigo=x["codigo"], ticketCant=float(x["ticketCant"]), pid=x.get("pid"), cant=float(x.get("cant") or x["ticketCant"]), costoUnit=float(x.get("costo") or 0),
                precioSugerido=float(x["sug"] or 0), nota=x["porque"][:1].upper() + x["porque"][1:] + (f". {x['nota']}" if x["nota"] and x["nota"] != x["porque"] else ""), nombre=x["nombre"], categoria=x["categoria"], granel=x["granel"])
           for x in plan if x["accion"] == "revisar"]
    total = r2(sum(t["total"] for t in tks))
    nc = sum(1 for h in hecho if not h.get("alta"))
    res = f"Se cargaron solos {nc} productos" + (f" y se dieron de alta {len(altas)} nuevos" if altas else "") + "." + (f" Faltan {len(rev)} por aclarar." if rev else "")
    fin = dict(estado="propuesta" if rev else "aplicada", auto=True, autoTs=now, avisos=avisos[:20], altas=altas, ticketsLeidos=tks, propuestaTs=now,
               propuesta=dict(proveedor=" + ".join(dict.fromkeys(t["proveedor"] for t in tks)), fecha=tks[0]["fecha"] if tks else "", total=total, resumen=res, lineas=rev))
    fin["aplicadoParcial" if rev else "aplicado"] = hecho
    if not rev:
        fin.update(aplicadoPor=UID, aplicadoTs=now)
    if not hecho and not rev:
        fin.update(estado="descartada", error="Ya se había cargado este ticket")
    W.append(w_upd(f"recibos/{rid}", fin, cuando=cuando))
    if len(W) > 490:
        sys.exit("Demasiados renglones para una sola carga; divídelo.")
    os.makedirs(CARGAS, exist_ok=True)
    fn = os.path.join(CARGAS, rid + ".json")
    commit(W)
    with open(fn, "w", encoding="utf-8") as fh:
        json.dump(dict(id=rid, ts=now, cambios=resp, lectura=lec), fh, ensure_ascii=False, indent=1)
    print(f"\nAPLICADO. {res} Total ${total:,.2f}. Estado: {fin['estado']}. Respaldo: cargas/{rid}.json")


def deshacer(rid):
    fn = os.path.join(CARGAS, rid + ".json")
    b = json.load(open(fn, encoding="utf-8"))
    now, W = int(time.time() * 1000), []
    for c in b["cambios"]:
        p = C.obtener("productos/" + c["pid"])
        if not p:
            continue
        u = {"actualizado": now}
        for k in ("costo", "precio"):
            if not c.get("alta") and k in c["despues"] and abs(float(p.get(k) or 0) - float(c["despues"][k])) < .01:
                u[k] = c["antes"].get(k) or 0
        W.append(w_upd("productos/" + c["pid"], u, -c["cant"] if c["cant"] else None))
        if c["cant"]:
            st = float(p.get("stock") or 0)
            W.append(w_set(f"movimientos/{nid()}", dict(tipo="ajuste", pid=c["pid"], nombre=p["nombre"], cant=-c["cant"], antes=st, despues=r3(st - c["cant"]), nota="Se deshizo la carga de un recibo", ts=now, uid=UID)))
    W.append(w_upd("recibos/" + rid, dict(estado="en_nas", auto=False, avisos=[], altas=[], aplicado=[], aplicadoParcial=[], ticketsLeidos=[])))
    commit(W)
    os.rename(fn, fn.replace(".json", f"_deshecho_{now}.json"))
    print("Deshecho:", len(b["cambios"]), "productos. Los productos nuevos quedan en el inventario con existencia 0.")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["buscar"]:
        cat = Catalogo()
        for q in a[1:]:
            print("#", q)
            for s, p in cat.candidatos(q, 6):
                print(f"   {s}  {p['id']}  {p['nombre']}  [{p.get('categoria')}] cód …{dig(p.get('codigo'))[-6:]}  precio {p.get('precio')}  costo {p.get('costo')}  hay {p.get('stock')}{' kg' if p.get('granel') else ''}")
        if not a[1:]:
            print("Categorías:", ", ".join(sorted(cat.cats)))
    elif a[:1] == ["procesar"] and len(a) >= 3:
        lec = json.load(open(a[2], encoding="utf-8"))
        cat, rec, plan, avisos, tks = planear(a[1], lec)
        mostrar(plan, avisos)
        if "--aplicar" in a:
            aplicar(a[1], lec, cat, rec, plan, avisos, tks)
        else:
            print("\n(ensayo: no se cambió nada)")
    elif a[:1] == ["deshacer"] and len(a) == 2:
        deshacer(a[1])
    else:
        print(__doc__)
