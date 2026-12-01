"""Arma configs/dims/capas-ambiente/ desde las descargas crudas del GeoServer del Ministerio
de Ambiente de la Nacion.

Hoy UNA capa: el **Ordenamiento Territorial de Bosques Nativos (OTBN) de Santiago del Estero**,
que es el mapa rojo/amarillo/verde de la Ley 26.331. Es la ultima de las trece tarjetas de la
hoja "BAJAR y agregar" del Excel de mapas de JC que faltaba publicar, y la unica que no se pudo
bajar del INTA: su ficha esta en el catalogo del nodo02 (dataset/11) pero su capa NO esta en el
WFS de ese nodo (de las 29 que sirve, ninguna es esa). El dato es provincial -lo elaboro la
Direccion General de Bosques de Santiago del Estero- y quien SI lo publica en un geoservicio es
el Ministerio de Ambiente de la Nacion, que es la via que quedo preguntada en el backlog 129
("el OTBN lo publican tambien el gobierno provincial y el Ministerio de Ambiente de la Nacion:
decinos si vamos por ahi") y que JC resolvio pidiendo el mapa. Procedencia, comandos y huellas
en configs/dims/capas-ambiente.yaml.

POR QUE ESTE MAPA IMPORTA, en la letra de JC (celda D214 de su Excel, justo debajo del link):

    "Iportancia de este mapa: Zona roja: NO se puede alterar el ecosistema (desmontar, etc.);
    Amarilla: Explotacion bajo determinadas condiciones. Verde: Libre disponibilidad"

Mismo criterio que pipeline/capas_inta.py, de donde sale toda la maquinaria (leer el SLD,
simplificar, armar las partes, escribir):
  - Determinista: misma descarga -> mismos archivos byte a byte.
  - Sin dependencias: solo la stdlib.
  - Coordenadas a 5 decimales (~1 metro) y sin puntos consecutivos repetidos.
  - La leyenda es del ORGANISMO, no nuestra: las tres categorias y sus colores se leen del SLD
    que publica su propio GeoServer por `GetStyles`. Un valor que el SLD no declare CORTA.

Tres cosas propias de esta capa, las tres medidas (ver el yaml):

  1. **No se recorta.** Es la capa de UNA provincia y todos sus vertices caen adentro de la
     caja provincial; el script lo verifica rasgo por rasgo y corta si alguno se sale, igual
     que las capas del nodo02 del INTA.

  2. **Un rasgo POR CATEGORIA, no uno por poligono.** La capa trae 23.347 rasgos repartidos en
     654.245 partes: publicar un rasgo por poligono serian 23.347 envoltorios repetidos y
     23.347 llamadas de dibujo en el navegador. Agrupadas por categoria son TRES rasgos y tres
     trazos, y el cartel no pierde nada porque dice la categoria. Es el mismo criterio con el
     que la cobertura del suelo nacional se publica con un rasgo por clase.

  3. **Su propia tolerancia de simplificacion**, mas gruesa que los 55 m de las capas del INTA:
     son 16,45 millones de vertices, casi cuatro veces la cobertura del suelo provincial. El
     numero esta medido capa por capa en configs/dims/capas-ambiente.yaml y no se cambia sin
     volver a medir.

Uso:
  python -m pipeline.capas_ambiente <carpeta de descargas> configs/dims/capas-ambiente
"""

import json
import os
import sys

from pipeline.capas_inta import (CAJA_PROVINCIA, clases_del_sld, partes_del_rasgo)
from pipeline.capas_ign import escribir
from pipeline.capas_pais import rasgos_del_archivo

# Tolerancia de simplificacion en grados (~222 m a esta latitud), la misma con la que se
# publica la cobertura del suelo del INTA. Medida sobre esta capa el 30-nov-2026: la tabla de
# tamanios por tolerancia y por corte de area esta en `transformacion.simplificacion` de
# configs/dims/capas-ambiente.yaml. No se toca sin volver a medir.
#
# Y NO HAY CORTE DE AREA MINIMA, a diferencia de las areas deforestadas del INTA, que descartan
# los parches de menos de 1 ha. Aca se midio que el corte conviene en bytes -de 4.690 a 3.603
# KB- y se decidio NO aplicarlo: en esa capa un parche chico es un pedazo mas de un fenomeno
# continuo, y aca cada poligono es UNA ZONA CON UN REGIMEN LEGAL. El corte de 1 ha se llevaria
# 11.073 de los 23.347 poligonos (el 47%), y un mapa al que le falta una zona roja chica no
# dice "casi lo mismo": dice otra cosa. Lo que se paga es peso, que se declara y se mide.
TOLERANCIA = 0.002

# El orden de la leyenda es el del SLD del organismo, que es el de la ley: de mayor a menor
# valor de conservacion. No se ordena alfabeticamente ni por cuantos poligonos tiene cada una.
CAPAS = (
    {"id": "ambiente-otbn-bosques-nativos",
     "crudo": "SE_2015_OTBN.json",
     "campo": "cat_cons",
     "salida": "otbn-bosques-nativos-2015.geojson",
     "geometria": "poligonos"},
)


def leyenda(capa, ruta_sld):
    """Las tres categorias del SLD: [(valor del campo, rotulo, color)], en el orden del estilo.

    El SLD del Ministerio de Ambiente filtra por `cat_cons` con los literales "I", "II" y "III"
    y nombra cada regla por extenso ("Categoria I: Alto valor de conservacion"). El rotulo que
    se publica es el NOMBRE de la regla y la clase que viaja en el dato tambien, por lo mismo
    que la cobertura del suelo publica el nombre y no el codigo `NIVEL3`: un cartel que dijera
    "II" no le sirve a nadie. El valor crudo queda solo como clave de traduccion.
    """
    clases = clases_del_sld(ruta_sld, capa["geometria"])
    ajenas = [c for c in clases if c["campo"] != capa["campo"]]
    if ajenas or not clases:
        raise SystemExit("[capas-ambiente] %s: el SLD no clasifica por %r (clasifica por %s)."
                         % (capa["id"], capa["campo"],
                            ", ".join(sorted(set(c["campo"] or "-" for c in clases)))))
    return [(c["valor"], " ".join(c["etiqueta"].split()), c["color"]) for c in clases]


def una_capa(entrada, salida, capa):
    crudo = os.path.join(entrada, capa["crudo"])
    sld = os.path.join(entrada, capa["crudo"].rsplit(".", 1)[0] + ".sld")
    for ruta in (crudo, sld):
        if not os.path.exists(ruta):
            raise SystemExit("[capas-ambiente] falta %s" % ruta)

    clases = leyenda(capa, sld)
    rotulo_de = dict((valor, rotulo) for valor, rotulo, _ in clases)
    oeste, sur, este, norte = CAJA_PROVINCIA

    # El archivo son 464 MB y `json.load` no sirve: el arbol de objetos pide varios gigabytes.
    # Se recorre rasgo por rasgo con el mismo lector que usan las capas nacionales.
    por_clase, antes, despues, partes, huecos, cuantos = {}, 0, 0, 0, 0, {}
    for rasgo in rasgos_del_archivo(crudo):
        geometria = rasgo.get("geometry") or {}
        if not geometria.get("coordinates"):
            continue
        valor = (rasgo.get("properties") or {}).get(capa["campo"])
        valor = "" if valor is None else str(valor).strip()
        cuantos[valor] = cuantos.get(valor, 0) + 1
        if valor not in rotulo_de:
            raise SystemExit(
                "[capas-ambiente] %s: un rasgo trae en %s el valor %r, que el SLD del "
                "Ministerio de Ambiente no declara. Una clase sin leyenda no se publica."
                % (capa["id"], capa["campo"], valor))
        suyas, a, d = partes_del_rasgo(geometria, TOLERANCIA)
        antes += a
        despues += d
        for anillos in suyas:
            for anillo in anillos:
                for x, y in anillo:
                    if not (oeste <= x <= este and sur <= y <= norte):
                        raise SystemExit(
                            "[capas-ambiente] %s: el vertice (%s, %s) cae fuera de la caja de "
                            "la provincia. Esta capa no es solo de Santiago del Estero y "
                            "necesita recorte antes de publicarse." % (capa["id"], x, y))
            huecos += len(anillos) - 1
        partes += len(suyas)
        por_clase.setdefault(valor, []).extend(suyas)

    # Un rasgo por categoria, en el orden del SLD, y las partes de cada uno ordenadas por su
    # primer vertice: dos corridas sobre la misma descarga tienen que dar el mismo archivo.
    rasgos = []
    for valor, rotulo, _ in clases:
        if valor not in por_clase:
            continue
        rasgos.append({"type": "Feature",
                       "properties": {"clase": rotulo},
                       "geometry": {"type": "MultiPolygon",
                                    "coordinates": sorted(por_clase[valor],
                                                          key=lambda p: p[0][0])}})
    bytes_escritos = escribir(salida, capa["salida"],
                              {"type": "FeatureCollection", "features": rasgos})
    print("[capas-ambiente] %-36s %d rasgos (%d partes, %d huecos), %d de %d vertices "
          "(%.0f%% menos), %d de %d clases del SLD, %d bytes"
          % (capa["salida"], len(rasgos), partes, huecos, despues, antes,
             100.0 * (1 - despues / float(antes or 1)), len(rasgos), len(clases),
             bytes_escritos))
    for valor, rotulo, _ in clases:
        print("[capas-ambiente]   %-44s %6d rasgos de origen" % (rotulo, cuantos.get(valor, 0)))
    return clases, set(r["properties"]["clase"] for r in rasgos)


def main(entrada, salida):
    os.makedirs(salida, exist_ok=True)
    bloques = []
    for capa in CAPAS:
        clases, usadas = una_capa(entrada, salida, capa)
        renglones = ["  %s:" % capa["id"], "    estilos:"]
        for _valor, rotulo, color in clases:
            if rotulo not in usadas:
                continue
            renglones.append("      - cuando: {clase: [%s]}" % json.dumps(rotulo,
                                                                         ensure_ascii=False))
            renglones.append("        rotulo: %s" % json.dumps(rotulo, ensure_ascii=False))
            renglones.append('        color: "%s"' % color)
        # El ultimo estilo es el general, que el build exige. Va SIN ROTULO: el script corta si
        # el dato trae una categoria que el SLD no declara, asi que no puede haber un rasgo sin
        # clase y un renglon "Sin clasificar" seria una clase imposible ocupando leyenda.
        renglones.append('      - {cuando: {}, rotulo: "", color: "#b9a79c"}')
        bloques.append("\n".join(renglones))
    print("\n[capas-ambiente] Para _protocolo-presentacion.yaml, "
          "colores.capas_de_contexto (colores del SLD del Ministerio de Ambiente):\n")
    print("\n".join(bloques))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("\n".join(__doc__.strip().splitlines()[-2:]))
    main(sys.argv[1], sys.argv[2])
