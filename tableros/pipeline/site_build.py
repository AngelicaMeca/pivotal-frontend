"""Build de los tableros: specs + marts -> contenido que dibuja el sitio Next.js.

Lo corre el agente constructor-dashboards. Es la etapa `site` de pipeline/cli.py.

    specs/modelos/*.yaml  +  marts/*.parquet
              |
              v
    public/plataforma/data/<slug>.json           un JSON por vista, con TODOS los textos resueltos
    src/tableros/contenido/paginas/<ruta>.json   una pagina por ruta: lo que antes se volcaba en
                                                 un template Jinja ahora lo dibuja el sitio, con un
                                                 componente por template (src/tableros/paginas/)
    src/tableros/estilos/pivotal.css             CSS generado desde el theme
    public/plataforma/geo, iconos, logo          assets copiados
(rutas relativas a la raiz del sitio, pivotal-landing-front, que contiene a tableros/)

Desde septiembre de 2026 los tableros viven dentro del sitio institucional, bajo /plataforma
(decision de Francisco). Este archivo sigue componiendo TODO el contenido; el sitio solo lo
dibuja. /plataforma/<seccion> es el tablero de cada base y /plataforma/<seccion>/<slug> cada
vista; /plataforma es la PORTADA, que no pasa por aca (no tiene datos: src/app/(sitio)/).

Reglas que este archivo hace cumplir (si alguna falla, el build corta):
  - todo cuadro tiene titulo de protocolo completo y pie de fuente
  - el titulo generado con los defaults coincide con el `titulo_protocolo_ejemplo` del spec
  - el organismo del pie coincide con la columna `fuente` del mart
  - todo eje vertical tiene 5 marcas o mas
  - las vistas `sensibilidad: comparativo` sin `aprobado_por` van a _privado/ y no se enlazan

Determinismo: sin timestamps, sin locale, sin azar. Todo diccionario que va a JSON sale
ordenado y todo listado del disco se lee con sorted(). Dos corridas dan bytes identicos.
"""
import argparse
import copy
import datetime
import hashlib
import itertools
import json
import os
import re
import shutil
import sys
import unicodedata

import duckdb
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from pipeline import hacienda as hac
from pipeline import pngs
from pipeline import precios as pc
from pipeline import presentacion as pr
from pipeline import forrajeras as forr
from pipeline import stock as stk
from pipeline import comercializacion as com
from pipeline import lecheria as lec
from pipeline import vegetales as veg
from pipeline import clima as cl
from pipeline import sepa_kml
from pipeline import fuentes_geo
from pipeline import capas_departamento as cap_dep
from pipeline import corpus
from pipeline import vigencia_geo

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR_MODELOS = os.path.join(RAIZ, "specs", "modelos")
DIR_MARTS = os.path.join(RAIZ, "marts")
DIR_SITE = os.path.join(RAIZ, "site")
DIR_TEMPLATES = os.path.join(DIR_SITE, "templates")
DIR_ASSETS = os.path.join(DIR_SITE, "assets")
# El sitio Next.js que dibuja los tableros es la carpeta que contiene a tableros/
DIR_SITIO_WEB = os.path.dirname(RAIZ)
DIR_PUBLICO = os.path.join(DIR_SITIO_WEB, "public", "plataforma")
DIR_CONTENIDO = os.path.join(DIR_SITIO_WEB, "src", "tableros", "contenido")
DIR_ESTILOS = os.path.join(DIR_SITIO_WEB, "src", "tableros", "estilos")
# Lo que el build genera dentro de public/plataforma (todo, salvo lo que no genera el build)
# `mapas` y `clima`: las imagenes de las galerias y la miniatura de las estaciones de
# AgroClima. Se borran para que un mapa que sale de la ventana no quede publicado.
GENERADOS_PUBLICOS = ("data", "geo", "iconos", "_privado", "mapas", "clima")

# Donde quedan montados los tableros dentro del sitio. Toda URL que escribe este archivo lleva
# el prefijo, y ninguna termina en barra (el sitio no usa trailingSlash).
PREFIJO = "/plataforma"
# "Inicio" es la PORTADA de B3 AgriFood Provincia (/plataforma), que no genera este archivo.
# Hasta el 26-oct-2026 era /plataforma/tableros, la home con el arbol tematico del indice; se
# saco a pedido de la usuaria (listaba bases sin maqueta ni pagina, justo lo que JC pide dejar
# fuera de la version publica, y la portada ya es la puerta de entrada).
INICIO = PREFIJO
GEOJSON = PREFIJO + "/geo/sde-departamentos.geojson"
# El mapa base de "Mostrar todo el pais": las 24 provincias continentales del IGN
# (pipeline/geojson_pais.py). Es CONTEXTO, no dato: con el boton prendido la provincia
# que se esta mirando la siguen dibujando sus propios departamentos, encima de este.
GEOJSON_PAIS = PREFIJO + "/geo/pais-provincias.geojson"
DIR_CONFIGS = os.path.join(RAIZ, "configs")

MEDIDAS = ["sup_sembrada_ha", "sup_cosechada_ha", "produccion_tn", "rendimiento_kg_ha"]
UNIDAD = {"sup_sembrada_ha": "ha", "sup_cosechada_ha": "ha",
          "produccion_tn": "tn", "rendimiento_kg_ha": "kg/ha"}
ETIQUETA_COLUMNA = {"sup_sembrada_ha": "Sup. sembrada (ha)",
                    "sup_cosechada_ha": "Sup. cosechada (ha)",
                    "produccion_tn": "Producción (tn)",
                    "rendimiento_kg_ha": "Rendimiento (kg/ha)"}
ETIQUETA_VARIABLE = {"sup_sembrada_ha": "Superficie sembrada",
                     "sup_cosechada_ha": "Superficie cosechada",
                     "produccion_tn": "Producción",
                     "rendimiento_kg_ha": "Rendimiento"}
# Version corta para los toggles que van adentro de un panel del tablero, donde el rotulo
# largo le come el lugar al titulo del cuadro.
# 1-oct-2026 (Francisco: "las palabras de los botones produccion y rendimiento que esten
# completas"): se dejan de abreviar. El motivo por el que estaban cortas era el lugar -el
# toggle vive adentro del panel del mapa- y ese motivo se cayo solo: al sacar SEMBRADA del
# mapa quedaron tres botones en vez de cuatro. La maqueta de JC no dice nada al respecto (su
# mapa no tiene toggle), asi que no hay regla suya que lo ate.
# 2-oct-2026 (Francisco, mirando el toggle: "ahi debe decir superficie"): la cosechada se
# nombra por su TIPO DE VARIABLE y no por su recorte, que es como se nombran las otras dos.
# "Cosechada" sola no decia de que, y los tres botones tienen que leerse como una misma
# serie: Superficie / Produccion / Rendimiento. No se pierde precision: el rotulo completo
# ("Superficie cosechada") viaja igual en el `aria-label` del boton -el `title` no sirve
# para esto, lo usa comun.js para el motivo de una opcion sin datos-, y la sembrada no esta
# en el mapa (regla de JC), asi que no hay con que confundirla.
ETIQUETA_CORTA = {"sup_sembrada_ha": "Sembrada", "sup_cosechada_ha": "Superficie",
                  "produccion_tn": "Producción", "rendimiento_kg_ha": "Rendimiento"}
NOMBRE_EJE = {"ha": "Hectáreas", "tn": "Toneladas", "kg/ha": "Kilos por hectárea", "%": "Porcentaje"}
# Como se nombra la estacion DENTRO de un titulo de la seccion 5. JC la escribe en
# mayusculas ("cartera de cultivos de VERANO"), que es lo unico que la distingue a simple
# vista de la cartera de invierno cuando los dos cuadros estan uno al lado del otro.
ESTACION_EN_TITULO = {"verano": "VERANO", "invierno": "INVIERNO"}
ESTACIONES = {"verano": "Cultivos de verano", "invierno": "Cultivos de invierno",
              "todos": "Todos los cultivos"}

# Estados en los que un cero NO es un cero (ver _comunes-base-9.estados_sin_dato).
NO_APLICA = {
    "sin_datos": set(MEDIDAS),
    "sembrado_sin_cosechar": {"sup_cosechada_ha", "produccion_tn", "rendimiento_kg_ha"},
    "produccion_no_informada": {"produccion_tn", "rendimiento_kg_ha"},
    "ok": set(),
}
DISPLAY_ESTADO = {"sin_datos": "Sin datos", "sembrado_sin_cosechar": "Sembrado sin cosechar",
                  "produccion_no_informada": "Sin dato", "ok": None}


# ===========================================================================
# Carga de specs
# ===========================================================================
def cargar_specs():
    """Specs que este build sabe renderizar.

    `construir: false` es la compuerta entre los dos agentes: constructor-reglas escribe el
    spec (que es la regla de negocio ya traducida y verificada) y constructor-dashboards lo
    prende cuando implementa el render de esa familia. Sin la compuerta, escribir un spec
    nuevo rompe el build hasta que alguien escriba el HTML, y las dos tareas no siempre pasan
    el mismo dia.
    """
    crudos, diferidos = {}, []
    for nombre in sorted(os.listdir(DIR_MODELOS)):
        if not nombre.endswith(".yaml") or nombre.startswith("_"):
            continue
        spec = pr.cargar_yaml(os.path.join(DIR_MODELOS, nombre))
        if not isinstance(spec, dict) or ("tipo" not in spec and "igual_que" not in spec):
            continue
        if spec.get("construir") is False:
            diferidos.append(nombre[:-5])
            continue
        crudos[nombre[:-5]] = spec
    if diferidos:
        print("[site] %d spec(s) escritos y todavia sin render (construir: false): %s"
              % (len(diferidos), ", ".join(diferidos)))
    resueltos, cache = {}, {}
    for id_spec in sorted(crudos):
        resueltos[id_spec] = resolver_herencia(id_spec, crudos, cache)
    return resueltos


def combinar(padre, hijo):
    salida = dict(padre)
    for clave, valor in hijo.items():
        if isinstance(valor, dict) and isinstance(salida.get(clave), dict):
            salida[clave] = combinar(salida[clave], valor)
        else:
            salida[clave] = valor
    return salida


def resolver_herencia(id_spec, crudos, cache):
    """Orden del protocolo: comunes -> igual_que -> el propio spec."""
    if id_spec in cache:
        return cache[id_spec]
    spec = crudos[id_spec]
    base = {}
    if spec.get("igual_que"):
        padre = spec["igual_que"]
        if padre not in crudos:
            raise pr.ErrorDeProtocolo("%s hereda de %s, que no existe" % (id_spec, padre))
        base = resolver_herencia(padre, crudos, cache)
    resuelto = combinar(base, spec)
    resuelto["slug_vista"] = id_spec
    cache[id_spec] = resuelto
    return resuelto


# ===========================================================================
# Hechos (marts)
# ===========================================================================
SQL_HECHOS = """
    SELECT ambito, provincia, geo_id, nivel_geo, campania,
           cultivo, cultivo_grupo, cultivo_rol, medida, valor, fuente
    FROM read_parquet('%s')
    ORDER BY ambito, provincia, geo_id, campania, cultivo, medida
"""


class Hechos:
    def __init__(self, con):
        ruta = os.path.join(DIR_MARTS, "hecho_cultivos.parquet")
        if not os.path.exists(ruta):
            sys.exit("[site] Falta marts/hecho_cultivos.parquet. Corre antes: make ingest && make marts")
        self.sde_depto, self.sde_prov = {}, {}
        self.comp_depto, self.pais = {}, {}
        self.fuentes = set()
        self.rol, self.grupo = {}, {}
        for fila in con.execute(SQL_HECHOS % ruta.replace("'", "''")).fetchall():
            (ambito, provincia, geo_id, nivel, campania, cultivo,
             grupo, rol, medida, valor, fuente) = fila
            self.fuentes.add(fuente)
            self.rol[cultivo] = rol
            self.grupo[cultivo] = grupo
            if ambito == "sde" and nivel == "departamento":
                destino = self.sde_depto.setdefault((geo_id, campania, cultivo), {})
            elif ambito == "sde" and nivel == "provincia":
                destino = self.sde_prov.setdefault((campania, cultivo), {})
            elif ambito == "comparativo":
                destino = self.comp_depto.setdefault((provincia, geo_id, campania, cultivo), {})
            elif ambito == "pais":
                destino = self.pais.setdefault((campania, cultivo), {})
            else:
                continue
            destino[medida] = valor

        self.nombre, self.deptos = {}, []
        for geo_id, nivel, nombre, provincia in con.execute(
                "SELECT geo_id, nivel_geo, nombre, provincia FROM read_parquet('%s') ORDER BY geo_id"
                % os.path.join(DIR_MARTS, "dim_geo.parquet")).fetchall():
            self.nombre[geo_id] = nombre
            if nivel == "departamento" and provincia == "sde":
                self.deptos.append(geo_id)
        self.orden_campania = {}
        for campania, orden in con.execute(
                "SELECT campania, orden FROM read_parquet('%s') ORDER BY orden"
                % os.path.join(DIR_MARTS, "dim_tiempo_campania.parquet")).fetchall():
            self.orden_campania[campania] = orden

        dim = pr.cargar_yaml(os.path.join(DIR_MODELOS, "dim-cultivos.yaml"))
        self.estacion = {c["cultivo"]: c["estacion"] for c in dim["cultivos"]}
        self.estacion_provisoria = {c["cultivo"] for c in dim["cultivos"] if c.get("a_confirmar")}

    # -- accesos ---------------------------------------------------------
    def medidas(self, geo, campania, cultivo):
        if geo == "provincia":
            return self.sde_prov.get((campania, cultivo))
        return self.sde_depto.get((geo, campania, cultivo))

    def nivel(self, geo):
        return "provincia" if geo == "provincia" else "departamento"


    def cultivo_para_titulo(self, cultivo):
        """Protocolo: rol agregado -> el grupo ('Soja total' -> 'Soja')."""
        if self.rol.get(cultivo) == "agregado":
            return self.grupo[cultivo]
        return cultivo


def estado_de(medidas):
    if not medidas:
        return "sin_datos"
    sembrada = medidas.get("sup_sembrada_ha") or 0.0
    cosechada = medidas.get("sup_cosechada_ha") or 0.0
    produccion = medidas.get("produccion_tn") or 0.0
    if sembrada <= 0 and cosechada <= 0 and produccion <= 0:
        return "sin_datos"
    if sembrada > 0 and cosechada == 0:
        return "sembrado_sin_cosechar"
    if cosechada > 0 and produccion == 0:
        return "produccion_no_informada"
    return "ok"


def valor_util(medidas, medida):
    """Devuelve (valor, estado). valor None = no se puede mostrar ni promediar."""
    estado = estado_de(medidas)
    if medida in NO_APLICA[estado]:
        return None, estado
    return medidas.get(medida), estado


# ===========================================================================
# Contexto de presentacion
# ===========================================================================
class Contexto:
    def __init__(self, hechos):
        self.protocolo = pr.cargar_protocolo()
        self.comunes = pr.cargar_comunes(9)
        self.theme = pr.cargar_theme()
        self.navegacion = pr.cargar_yaml(os.path.join(DIR_SITE, "navegacion.yaml"))
        self.hechos = hechos
        self.precision = pr.Precision(self.comunes)
        self.colores = pr.Colores(self.protocolo, self.comunes, self.theme)
        self.titulador = pr.Titulador(self.protocolo, self.comunes, 9)
        ventana = self.comunes["ventana_campanias"]
        self.ventana = list(ventana["resueltas_2026_07_30"])
        self.campania_defecto = ventana["campania_por_defecto"]
        self.ventanas = {"ventana_campanias": self.ventana}
        self.notas = self.comunes["notas_metodologicas"]
        self.color_cultivo = colores_por_cultivo(self.colores, hechos,
                                                 self.campania_defecto)
        self.departamento_defecto = departamento_de_mayor_produccion(self)
        # Asignacion icono -> cultivo (site/iconos-cultivo.yaml, habilitada el 10-ago-2026).
        # Un cultivo puede declarar null (sin icono, ej. Lenteja); uno AUSENTE es un error:
        # obliga a decidir el icono de cada cultivo nuevo en vez de dejarlo caer en silencio.
        self.iconos_cultivo = iconos_yaml()["cultivos"]

    # -- textos ---------------------------------------------------------
    def pie(self, spec):
        esperado = (spec.get("fuente") or {}).get("organismo_esperado")
        reales = sorted(self.hechos.fuentes)
        if esperado and reales != [esperado]:
            raise pr.ErrorDeProtocolo(
                "%s espera fuente %r y el mart trae %r" % (spec["slug_vista"], esperado, reales))
        publicacion = (spec.get("fuente") or {}).get("publicacion")
        # Forma literal del mockup de JC para la base 9 (tercera tanda del 10-ago-2026):
        # "Fuente: MAGyP (Ministerio de Agricultura, Ganadería y Pesca)". La declara el
        # protocolo (pie_de_fuente.aclaracion_base_9; backlog 14, respondida) y solo aplica
        # cuando el organismo del mart es exactamente MAGyP: SENASA y las demas no cambian.
        aclaracion = self.protocolo["pie_de_fuente"]["publicacion"].get("aclaracion_base_9")
        if aclaracion and reales == ["MAGyP"] and not publicacion:
            return (aclaracion["plantilla"]
                    .replace("{organismo}", "MAGyP")
                    .replace("{aclaracion}", aclaracion["texto"]))
        return pr.pie_de_fuente(self.protocolo, reales, publicacion)

    def subtitulo_unidad(self, unidad):
        return pr.subtitulo_por_unidad(self.protocolo, unidad)

    def eje(self, valores, unidad, decimales=0, sufijo=""):
        limpios = [v for v in valores if v is not None]
        marcas = pr.marcas_eje(min(limpios + [0.0]), max(limpios + [0.0]))
        return self._con_etiquetas(marcas, unidad, decimales, sufijo)

    def _con_etiquetas(self, marcas, unidad, decimales, sufijo):
        etiquetas = {clave_js(m): pr.fmt_numero(m, decimales) + sufijo for m in marcas["marcas"]}
        return {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
                "etiquetas": etiquetas, "nombre": NOMBRE_EJE[unidad],
                "minimo": minimo_rotuladas()}

    def eje_secundario(self, valores, unidad, intervalos):
        limpios = [v for v in valores if v is not None]
        marcas = pr.marcas_eje_secundario(min(limpios + [0.0]), max(limpios + [0.0]), intervalos)
        return self._con_etiquetas(marcas, unidad, 0, "")

    def titulo(self, spec, valores, campanias=None, tipo=None, grafico=None):
        return self.titulador.componer(
            spec, valores, self.hechos.nombre, campanias_efectivas=campanias,
            ventanas=self.ventanas, tipo=tipo, grafico=grafico)

    def notas_de(self, spec, extra=()):
        ids = list(spec.get("notas_metodologicas") or []) + list(extra)
        vistas, salida = set(), []
        for nota_id in ids:
            if nota_id in vistas or nota_id not in self.notas:
                continue
            vistas.add(nota_id)
            nota = self.notas[nota_id]
            salida.append({"titulo": nota["titulo"], "texto": " ".join(nota["texto"].split())})
        return salida


def clave_js(valor):
    """Misma representacion que String(n) en el navegador, para poder indexar por el valor."""
    numero = float(valor)
    return str(int(numero)) if numero.is_integer() else repr(numero)


def limpiar(texto):
    return " ".join(str(texto).split())


# ===========================================================================
# Opciones de filtros
# ===========================================================================
def cultivos_con_datos(ctx, roles=("agregado", "simple"), en_departamento=True):
    """TODOS los cultivos de la fuente con datos en la ventana. Es la lista de los AGREGADOS
    (total "fina y gruesa", anillo de participacion y su "Resto", ranking total): del calculo
    no se oculta ningun dato. Para lo que se DIBUJA por cultivo, ver cultivos_visibles."""
    hechos = ctx.hechos
    encontrados = set()
    fuente = hechos.sde_depto if en_departamento else hechos.sde_prov
    for clave in fuente:
        cultivo = clave[-1]
        campania = clave[-2]
        if campania in ctx.ventana and hechos.rol.get(cultivo) in roles:
            encontrados.add(cultivo)
    return sorted(encontrados, key=pr.clave_alfabetica)


# Aviso unico por build de los cultivos con datos que quedan fuera del catalogo de JC.
_FUERA_DE_CATALOGO_AVISADOS = set()


def cultivos_visibles(ctx, roles=("agregado", "simple"), en_departamento=True):
    """Catalogo de JC ∩ con datos en la ventana (formato_v1.selectores.cultivo.universo_visible).

    Es el universo de lo ELEGIBLE y lo DIBUJADO por cultivo: chips del selector, series
    individuales, filas y porciones con nombre propio. Un cultivo con datos pero sin icono
    asignado en site/iconos-cultivo.yaml (null o ausente; hoy Lenteja y Alpiste) NO se dibuja,
    y no es un error: sus datos siguen adentro de los agregados (cultivos_con_datos). Alta:
    JC manda el icono y se agrega al catalogo (backlog 37). Correccion de Facu, 10-ago-2026:
    "Los datos que NO ESTAN no se ponen en los graficos, ej. la lenteja".
    """
    con_datos = cultivos_con_datos(ctx, roles, en_departamento)
    visibles = [c for c in con_datos if ctx.iconos_cultivo.get(c)]
    for cultivo in con_datos:
        if cultivo not in visibles and cultivo not in _FUERA_DE_CATALOGO_AVISADOS:
            _FUERA_DE_CATALOGO_AVISADOS.add(cultivo)
            print("[site] %r tiene datos pero esta fuera del catalogo de JC "
                  "(site/iconos-cultivo.yaml): sin chip ni serie propia; "
                  "sus datos siguen en los agregados." % cultivo)
    return visibles


def opciones(valores, etiquetas=None):
    return [{"v": v, "t": (etiquetas or {}).get(v, v)} for v in valores]


# --------------------------------------------------------------------------
# ACLARACIONES DE TERMINOS (protocolo, formato_v1.aclaraciones_de_terminos)
# --------------------------------------------------------------------------
# JC, hoja INDICACIONES de su maqueta: "sera necesario agregar ACLARACIONES de terminos que se
# podran visualizar con un mouseover o click... y un mini popup con el texto aclaratorio".
#
# El build NO escribe HTML: lo que hace es PARTIR el texto en pedazos y marcar cual de ellos
# es un termino. El componente de la pagina dibuja los pedazos y el JS abre el recuadro. Un
# texto sin ningun termino devuelve None y el componente escribe el string de siempre, asi que
# agregar el glosario no cambia una sola letra de lo que ya se veia.
_GLOSARIO = None


def glosario():
    """{id: {termino, aclaracion, formas}} de site/glosario.yaml. {} si el archivo no esta."""
    global _GLOSARIO
    if _GLOSARIO is None:
        ruta = os.path.join(DIR_SITE, "glosario.yaml")
        datos = pr.cargar_yaml(ruta) if os.path.exists(ruta) else None
        _GLOSARIO = (datos or {}).get("terminos") or {}
    return _GLOSARIO


def _plano(texto):
    """Minusculas y sin acentos: el cotejo no puede depender de como se escribio la palabra."""
    return "".join(c for c in unicodedata.normalize("NFKD", texto.lower())
                   if not unicodedata.combining(c))


def _formas_ordenadas():
    """[(forma_plana, id_de_termino), ...] de la mas larga a la mas corta.

    De la mas larga primero para que "superficie cosechada" gane sobre "cosechada" y
    "precios corrientes" sobre "precio corriente": si no, la forma corta se comeria el
    principio de la larga y la aclaracion seria la equivocada.
    """
    pares = []
    for clave in sorted(glosario()):
        for forma in glosario()[clave].get("formas") or []:
            pares.append((_plano(forma), clave))
    pares.sort(key=lambda par: (-len(par[0]), par[0]))
    return pares


def _es_letra(caracter):
    return caracter.isalnum() or caracter in "áéíóúüñÁÉÍÓÚÜÑ"


def partes_con_terminos(texto):
    """Parte `texto` en pedazos y marca los terminos del glosario. None si no hay ninguno.

    Devuelve [{"t": "..."}, {"t": "...", "termino": "dtv"}, ...]. Solo la PRIMERA aparicion
    de cada termino (un parrafo con seis subrayados no se lee) y solo palabras enteras.
    """
    if not texto:
        return None
    plano = _plano(texto)
    encontrados = []            # (inicio, fin, id)
    usados = set()
    for forma, clave in _formas_ordenadas():
        if clave in usados:
            continue
        desde = 0
        while True:
            i = plano.find(forma, desde)
            if i < 0:
                break
            fin = i + len(forma)
            antes_ok = i == 0 or not _es_letra(texto[i - 1])
            despues_ok = fin >= len(texto) or not _es_letra(texto[fin])
            solapa = any(not (fin <= a or i >= b) for a, b, _ in encontrados)
            if antes_ok and despues_ok and not solapa:
                encontrados.append((i, fin, clave))
                usados.add(clave)
                break
            desde = i + 1
    if not encontrados:
        return None
    encontrados.sort()
    partes, cursor = [], 0
    for inicio, fin, clave in encontrados:
        if inicio > cursor:
            partes.append({"t": texto[cursor:inicio]})
        partes.append({"t": texto[inicio:fin], "termino": clave})
        cursor = fin
    if cursor < len(texto):
        partes.append({"t": texto[cursor:]})
    return partes


def anotar_termino(destino, campo):
    """Le agrega a `destino` el campo `<campo>_partes` si su texto tiene algun termino."""
    partes = partes_con_terminos(destino.get(campo))
    if partes:
        destino[campo + "_partes"] = partes
    return destino


def anotar_glosario(datos, terminos_datos=()):
    """Marca los terminos en los textos ESTATICOS de una pagina y devuelve sus definiciones.

    La lista de abajo es la que fija el protocolo
    (`formato_v1.aclaraciones_de_terminos.donde_se_marca`): rotulos de filtro, titulos y
    subtitulos de cuadro, notas metodologicas y la bajada de la seccion. Adentro de un chip no
    se marca nada: el chip ya es un boton y no se puede meter otro boton adentro.

    Los titulos que cambian con la seleccion no pasan por aca -viven en el JSON de datos y los
    marca `normalizar_paneles`-, pero sus terminos llegan en `terminos_datos` para que la
    pagina traiga tambien esas definiciones.
    """
    usados = set(terminos_datos)

    def marcar(destino, campo):
        if not isinstance(destino, dict):
            return
        anotar_termino(destino, campo)
        for parte in destino.get(campo + "_partes") or ():
            if parte.get("termino"):
                usados.add(parte["termino"])

    for clave in ("filtros_periodo", "filtros_barra"):
        for filtro in datos.get(clave) or ():
            marcar(filtro, "etiqueta")
    for filtro in (datos.get("filtros_panel") or {}).values():
        marcar(filtro, "etiqueta")
    marcar(datos.get("filtro_selector") or {}, "etiqueta")
    for panel in datos.get("paneles") or ():
        for campo in ("titulo", "subtitulo", "rotulo"):
            marcar(panel, campo)
    for nota in (datos.get("vista") or {}).get("notas") or ():
        marcar(nota, "texto")
    marcar(datos.get("seccion") or {}, "bajada")

    return {clave: {"termino": glosario()[clave]["termino"],
                    "aclaracion": " ".join(glosario()[clave]["aclaracion"].split())}
            for clave in sorted(usados) if clave in glosario()}


# --------------------------------------------------------------------------
# CROMADA POR AREA (protocolo, formato_v1.cromada_por_area)
# --------------------------------------------------------------------------
# Un area (una rama de site/navegacion.yaml) puede pisar parte de la paleta de cromo. Los
# unicos tokens que puede pisar son los de CROMO: el lienzo, los paneles, la tipografia y los
# colores de datos no dependen del area. Si un theme nombra otra cosa, el build corta: es la
# forma de que "cromada" no se convierta en "tema alternativo por seccion".
TOKENS_DE_CROMADA = ("cromo", "cromo_oscuro", "seleccion", "borde_panel", "enlace",
                     "sobre_cromo", "sobre_seleccion")
# Claves del bloque que son documentacion y no colores.
_CLAVES_NO_COLOR = ("contraste_medido",)


def cromadas_del_theme(theme):
    """[(id_de_rama, [(token, hex), ...]), ...] ordenado, para el CSS. Vacio si no hay bloque."""
    salida = []
    for rama in sorted(theme.get("cromadas") or {}):
        bloque = theme["cromadas"][rama] or {}
        tokens = []
        for token in sorted(bloque):
            if token in _CLAVES_NO_COLOR:
                continue
            if token not in TOKENS_DE_CROMADA:
                raise pr.ErrorDeProtocolo(
                    "La cromada %r de site/theme.yaml pisa %r, que no es un token de cromo. "
                    "Solo se pueden pisar: %s" % (rama, token, ", ".join(TOKENS_DE_CROMADA)))
            tokens.append((token.replace("_", "-"), bloque[token]))
        if tokens:
            salida.append((rama, tokens))
    return salida


def clase_de_cromada(theme, rama):
    """La clase de cuerpo que le toca a una seccion segun su rama, o "" si usa la del sitio."""
    if not rama:
        return ""
    bloque = (theme.get("cromadas") or {}).get(rama) or {}
    if not [k for k in bloque if k not in _CLAVES_NO_COLOR]:
        return ""
    return "cromada-%s" % rama


# --------------------------------------------------------------------------
# EJE VERTICAL: el minimo de marcas ROTULADAS viaja con cada eje
# --------------------------------------------------------------------------
# Regla de JC (protocolo, `eje_vertical.minimo_marcas_rotuladas`), ratificada el 29-sep-2026
# en la hoja INDICACIONES de su maqueta: "en el eje vertical, la escala debe tener un minimo
# de 5 valores". `marcas_eje` ya garantiza 5 marcas CALCULADAS; esto es lo que hace que el
# navegador no pueda rotular menos de 5. El numero no se escribe en el JS: sale del protocolo,
# se mete en cada objeto de eje y el dibujante lo lee de ahi.
_MINIMO_ROTULADAS = None


def minimo_rotuladas():
    global _MINIMO_ROTULADAS
    if _MINIMO_ROTULADAS is None:
        _MINIMO_ROTULADAS = pr.minimo_marcas_rotuladas(pr.cargar_protocolo())
    return _MINIMO_ROTULADAS


# --------------------------------------------------------------------------
# ICONOS (protocolo, formato_v1.iconografia.vuelta_al_paquete_de_jc)
# --------------------------------------------------------------------------
# Los iconos de PRODUCTO son los PNG de JC: site/assets/iconos/bn/ para el inactivo y
# site/assets/iconos/color/ para el activo. Dos dibujos distintos, no dos tintas del mismo,
# que es lo que pide JC en la hoja INDICACIONES de su maqueta ("el icono de soja esta en color
# y el resto en B&W").
# Las excepciones las declara site/iconos-cultivo.yaml en el bloque `trazo` y salen de
# site/assets/iconos/trazo/. Desde el 30-sep-2026 son solo DOS iconos de interfaz (exportar
# como PDF y el asistente IA): JC mando "specs/fuentes/000 Iconos.docx" con la batata y el
# zoom, que eran los dos que se dibujaban aparte, y ya no queda ninguna excepcion de PRODUCTO.
#
# Lo que el sitio realmente usa se junta aca y `escribir_sitio` copia SOLO eso a
# public/plataforma/iconos/ (el catalogo completo son 202 archivos y se usan ~25).
# Es un set de pares (variante, nombre); ordenado al escribir, para determinismo.
_ICONOS_USADOS = set()

VARIANTES_ICONO = ("bn", "color")

# Que color toma el trazo de un icono de INTERFAZ en cada variante (los de `trazo` con
# `tema: true`). Sale del theme, asi que se re-brandea sin tocar codigo (F3). Los iconos de
# producto no pasan por aca: son dibujos, no cromo.
COLOR_TRAZO = {"bn": "texto_apoyo", "color": "texto"}

# Asignacion completa de site/iconos-cultivo.yaml, cacheada: la piden los dos Ctx y cada
# resolucion de icono.
_ICONOS_YAML = None


def iconos_yaml():
    global _ICONOS_YAML
    if _ICONOS_YAML is None:
        _ICONOS_YAML = pr.cargar_yaml(os.path.join(DIR_SITE, "iconos-cultivo.yaml"))
    return _ICONOS_YAML


def ruta_icono(variante, nombre):
    """Ruta publica del icono en esa variante, verificando que el archivo exista.

    Devuelve un .png cuando el icono sale del paquete de JC y un .svg cuando sale de la lista
    de excepciones (`trazo` en site/iconos-cultivo.yaml). El que llama no necesita saber cual
    es cual: le llega una ruta.
    """
    if variante not in VARIANTES_ICONO:
        raise pr.ErrorDeProtocolo("Variante de icono desconocida: %r" % variante)
    excepciones = iconos_yaml().get("trazo") or {}
    if nombre in excepciones:
        declaracion = excepciones[nombre] or {}
        archivo = declaracion.get(variante) or (nombre + ".svg")
        origen = os.path.join(DIR_ASSETS, "iconos", "trazo", archivo)
        if not os.path.exists(origen):
            raise pr.ErrorDeProtocolo(
                "El icono %r esta declarado en el bloque `trazo` de site/iconos-cultivo.yaml "
                "pero falta site/assets/iconos/trazo/%s." % (nombre, archivo))
        _ICONOS_USADOS.add((variante, nombre))
        return "%s/iconos/%s/%s.svg" % (PREFIJO, variante, nombre)
    origen = os.path.join(DIR_ASSETS, "iconos", variante, nombre + ".png")
    if not os.path.exists(origen):
        raise pr.ErrorDeProtocolo(
            "No hay icono %r en el paquete de JC (falta site/assets/iconos/%s/%s.png). "
            "Si el producto no esta en su catalogo, va al bloque `trazo` de "
            "site/iconos-cultivo.yaml con su dibujo propio."
            % (nombre, variante, nombre))
    _ICONOS_USADOS.add((variante, nombre))
    return "%s/iconos/%s/%s.png" % (PREFIJO, variante, nombre)


def copiar_iconos(escritor, theme):
    """Escribe en el sitio los iconos que la construccion uso, y solo esos.

    - PNG de JC: se copian SIN el fondo plano #f7f7f7 con que vienen (pipeline/pngs.py). El
      archivo original no se toca: site/assets/iconos/ se trata como raw/.
    - SVG de trazo: los de interfaz se pintan con el color que les toca en el theme (vienen
      con `currentColor`, que un <img> no hereda). Un eventual SVG de PRODUCTO iria tal cual,
      sin tema, porque son dibujos con sus propios colores igual que los PNG de JC; hoy no
      queda ninguno (la batata paso al paquete de JC el 30-sep-2026).
    """
    excepciones = iconos_yaml().get("trazo") or {}
    for variante, nombre in sorted(_ICONOS_USADOS):
        if nombre in excepciones:
            declaracion = excepciones[nombre] or {}
            archivo = declaracion.get(variante) or (nombre + ".svg")
            with open(os.path.join(DIR_ASSETS, "iconos", "trazo", archivo),
                      encoding="utf-8") as f:
                dibujo = f.read()
            if declaracion.get("tema"):
                dibujo = dibujo.replace("currentColor", theme["colores"][COLOR_TRAZO[variante]])
            escritor.texto("public/plataforma/iconos/%s/%s.svg" % (variante, nombre), dibujo)
            continue
        origen = os.path.join(DIR_ASSETS, "iconos", variante, nombre + ".png")
        with open(origen, "rb") as f:
            crudo = f.read()
        escritor.binario("public/plataforma/iconos/%s/%s.png" % (variante, nombre),
                         pngs.sin_fondo(crudo, origen))


# Acciones que el sitio sabe hacer desde el pie de un cuadro y desde la tira suelta del pie
# del tablero (las engancha src/tableros/cliente/comun.js). Un spec que declare otra cosa es un
# error de protocolo: la regla es que no se dibujan botones que no hacen nada.
#   exportar-pdf     imprime el tablero entero con la seleccion vigente (el PDF lo arma el navegador)
#   zoom             abre ESE cuadro a pantalla completa, con sus controles en grande
#   mas-informacion  abre el popup con la seccion 5 de la maqueta (bloques 5.1 a 5.4)
# `volver-atras`: "Regresar a la pantalla anterior" (JC, 25-oct-2026). Vuelve por la historia
# del navegador y no a una pagina escrita en el spec, que era lo que lo confundia.
ACCIONES_UTILIDAD = ("exportar-pdf", "zoom", "mas-informacion", "volver-atras")

# Las banderas de idioma de la cabecera: las de la maqueta del SID de JC (site/assets/banderas/).
BANDERAS_IDIOMA = {"es": "banderas/es.png", "en": "banderas/en.png", "pt": "banderas/pt.png"}


def banderas_idioma():
    """Las banderas de la cabecera. Desde el 20-oct-2026 vuelven a ser BANDERAS (revision de JC
    del 16-oct-2026: "POR FAVOR AGREGAR LAS BANDERAS!!!!!!!"): las de su maqueta del SID
    (Argentina, Reino Unido y Brasil), en site/assets/banderas/. La sigla viaja igual en el texto
    accesible. Del 22-sep al 20-oct iban como sigla en monoespaciada. Van en las secciones con
    `cabecera_banderas` o, con `cabecera_banderas_todas` en navegacion.yaml, en todas las paginas."""
    return [{"codigo": codigo, "nombre": nombre, "activa": activa,
             "imagen": "%s/%s" % (PREFIJO, BANDERAS_IDIOMA[codigo])}
            for codigo, nombre, activa in (("es", "Español", True), ("en", "Inglés", False),
                                           ("pt", "Português", False))]


def accion_de_cuadro(item, destino, url_de, slug_tablero, id_panel, variante=None):
    """Un item del pie de un cuadro: "Más información →" o "Generar PDF".

    Es la tira que JC dibuja al pie de cada cuadro de la maqueta "Agri 2" (celdas H54/AX54 y
    BF32/AA54/BF54) y que Francisco fijo como regla del tablero el 23-sep-2026, en lugar de
    un panel de utilidades unico al final.

    Dos formas, igual que en el panel UTILIDADES:
      - con `accion`, es un boton de verdad y la engancha comun.js por su data-utilidad;
      - con `destino`, es un link a una vista publicada;
      - sin ninguna de las dos, queda deshabilitado con "Próximamente". Nunca se dibuja un
        boton que no hace nada sin decirlo.
    """
    accion = item.get("accion")
    if accion is not None and accion not in ACCIONES_UTILIDAD:
        raise pr.ErrorDeProtocolo(
            "El pie del panel %s del tablero %s pide la accion %r, que el sitio no sabe "
            "hacer. Acciones disponibles: %s"
            % (id_panel, slug_tablero, accion, ", ".join(ACCIONES_UTILIDAD)))
    if destino is not None and destino not in url_de:
        raise pr.ErrorDeProtocolo(
            "El 'Más información' del panel %s del tablero %s apunta a la vista %s, que no "
            "esta en ninguna seccion de site/navegacion.yaml"
            % (id_panel, slug_tablero, destino))
    salida = {"id": item["id"], "etiqueta": item["etiqueta"],
              "flecha": bool(item.get("flecha")),
              "href": url_de[destino] if destino else None,
              "accion": accion,
              # QUE bloque del popup abre este boton, cuando el tablero tiene mas de uno. En
              # la hoja "Agri 2" JC dibuja DOS "Más información" -uno por columna- y sus
              # observaciones les dan contenido distinto: el de la izquierda abre los cortes
              # de DTV y el de la derecha el mapa de las estimaciones de superficie. En la
              # hoja "Agri 1" hay uno solo y esto viaja en None.
              "variante": variante,
              # `arriba`: la accion va ARRIBA del tablero y no en la tira del pie. Lo pidio JC
              # el 25-oct-2026 para el link a la matriz origen-destino ("POR FAVOR CAMBIAR DE
              # UBICACION EL LINK DE ACCESO... Esta abajo y habria que subirla"), que el mismo
              # dibuja en la fila 14 de su hoja "GanBov DTE". "Generar PDF" se queda abajo.
              "arriba": bool(item.get("arriba")),
              "rotulo": item.get("rotulo", "Próximamente")}
    if item.get("icono"):
        salida["icono"] = ruta_icono("color", item["icono"])
    return salida


# ---------------------------------------------------------------------------
# CRUZAR DATOS: la comparacion del zoom (Francisco, 24-sep-2026)
# ---------------------------------------------------------------------------
# Francisco eligio DOS formas de cruce y descarto la tercera (unir bases distintas):
#   - dos valores del mismo filtro (dos cultivos, dos productos, dos anios);
#   - dos medidas de la misma base, con dos ejes si no comparten unidad.
#
# Va ADENTRO DEL ZOOM y en ningun otro lado: el tablero es la maqueta literal de JC -cuatro
# cuadros, una pantalla- y meterle selectores de comparacion rompe justo lo que el pidio que
# se respetara. Al cerrar el zoom la comparacion se apaga.
#
# Solo la ofrecen las formas de SERIE TEMPORAL, que son las unicas donde una segunda serie se
# lee sin mentir. En el mapa no (un mapa no admite dos cultivos encima), en el anillo tampoco
# (dos anillos superpuestos no son nada), en el ranking tampoco (dos ordenes distintos en la
# misma tabla) y en las barras apiladas tampoco: el alto de la pila es un total, y dos totales
# encimados dejan de poder leerse. El cuadro de precios del MCBA queda afuera por payload, y
# esta escrito en su spec.
FORMAS_QUE_COMPARAN = ("tendencia", "combo")


def opciones_de_comparacion(filtro):
    """Las opciones del filtro que se compara, sin el cromo que no hace falta en un <select>.

    No se duplica ningun catalogo: son las mismas opciones que ya viajan en el filtro. La que
    este puesta en el tablero la esconde el navegador (comparar un valor consigo mismo son dos
    lineas identicas), y por eso la lista viaja entera.
    """
    return [{"v": opcion["v"], "t": opcion["t"]} for opcion in filtro["opciones"]]


def bloque_comparacion(definicion, filtros, id_panel, slug):
    """El bloque `comparacion` de un panel para el JSON de la pagina, o None si no compara.

    Todos los textos salen del spec. Las plantillas llevan slots que sustituye el navegador
    ({valor} y {medida} para la leyenda, {titulo} y {otro} para el titulo, {nota} y {otra}
    para el pie): el sitio no compone frases, solo reemplaza.
    """
    declarada = definicion.get("comparacion")
    if not declarada:
        return None
    forma = definicion.get("forma", id_panel)
    if forma not in FORMAS_QUE_COMPARAN:
        raise pr.ErrorDeProtocolo(
            "El panel %s del tablero %s declara comparacion y su forma es %r. Solo comparan "
            "las formas de serie temporal %s: en las demas una segunda serie no se lee sin "
            "mentir" % (id_panel, slug, forma, ", ".join(FORMAS_QUE_COMPARAN)))
    filtro = next((f for f in filtros if f["id"] == declarada["filtro"]), None)
    if filtro is None:
        raise pr.ErrorDeProtocolo(
            "El panel %s del tablero %s compara por el filtro %r, que el tablero no tiene"
            % (id_panel, slug, declarada["filtro"]))
    medidas = declarada.get("medidas")
    return {
        "filtro": filtro["id"],
        "rotulo": declarada["rotulo"],
        "ninguno": declarada["ninguno"],
        "opciones": opciones_de_comparacion(filtro),
        "plantilla_serie": declarada["plantilla_serie"],
        "plantilla_titulo": declarada["plantilla_titulo"],
        "plantilla_titulo_medida": declarada["plantilla_titulo_medida"],
        "plantilla_nota": declarada["plantilla_nota"],
        "nota": limpiar(declarada["nota"]),
        "medidas": {"rotulo": medidas["rotulo"], "ninguna": medidas["ninguna"],
                    "opciones": [{"v": o["v"], "t": o["t"]} for o in medidas["opciones"]]}
                   if medidas else None,
    }


def medida_extra(ctx, medida, nombre, puntos, textos, eje=None, eje2=None):
    """Una serie de SEGUNDA MEDIDA para un cuadro que la ofrece en el zoom.

    `eje` reemplaza a la escala principal del cuadro (cuando la medida comparte unidad con lo
    que ya esta dibujado y las dos entran en un eje) y `eje2` es una escala nueva a la derecha
    (cuando no la comparte). Va una de las dos y nunca las dos: es la regla 3 de JC, "si
    comparten unidad, un solo eje; si no, dos ejes con su unidad rotulada".
    """
    return {"id": medida, "nombre": nombre,
            "color": ctx.colores.solido(medida), "color_comp": ctx.colores.comparacion(medida),
            "puntos": puntos, "textos": textos, "eje": eje, "eje2": eje2}


def filtros_por_panel(filtros):
    """Que filtro se dibuja dentro de que panel del tablero.

    Un filtro de zona `panel` puede declarar UN panel (`panel`, el caso de siempre: el toggle
    de variable del mapa) o VARIOS (`paneles`, cada uno con sus propias etiquetas). El segundo
    caso es el de la maqueta "Agri 2": el producto se dibuja dos veces, rotulado "DTV Cebolla"
    en el cuadro de DTV y "Cebolla" en el de estimaciones, y es UN SOLO filtro. La clave de la
    combinacion lo nombra una sola vez y comun.js mantiene los dos dibujos en sincronia.
    """
    salida = {}
    for filtro in filtros:
        if filtro.get("zona") != "panel":
            continue
        if filtro.get("paneles"):
            for destino in filtro["paneles"]:
                copia = {clave: valor for clave, valor in filtro.items() if clave != "paneles"}
                copia["panel"] = destino["panel"]
                copia["opciones"] = destino["opciones"]
                salida[destino["panel"]] = copia
        else:
            salida[filtro["panel"]] = filtro
    return salida


def iconos_de_cultivo(ctx, cultivo):
    """Par (bn, color) de rutas publicas del icono del cultivo, o (None, None) si no tiene.

    La asignacion vive en site/iconos-cultivo.yaml (decision del 10-ago-2026, backlog 26).
    Un cultivo sin icono (null o ausente) NO es un error: queda fuera del universo visible
    (cultivos_visibles) y no llega a dibujarse. El unico error que corta el build es un
    cultivo DEL catalogo cuyo archivo de icono falta (lo verifica ruta_icono).
    """
    nombre = ctx.iconos_cultivo.get(cultivo)
    if not nombre:
        return None, None
    return ruta_icono("bn", nombre), ruta_icono("color", nombre)


def con_iconos_de_cultivo(ctx, lista_opciones):
    """Anota cada opcion de un filtro de cultivo con sus dos variantes de icono.

    B&W en reposo y color en el seleccionado: asi se ve en la captura del 10-ago; el cambio
    lo hace el CSS, aca solo viajan las dos rutas.
    """
    for opcion in lista_opciones:
        if opcion["v"] == TODOS:
            continue
        bn, color = iconos_de_cultivo(ctx, opcion["v"])
        if bn:
            opcion["icono"], opcion["icono_color"] = bn, color
    return lista_opciones


def filtro_cultivo(ctx, cultivos, defecto):
    return {"id": "cultivo", "etiqueta": "Cultivo",
            "opciones": con_iconos_de_cultivo(ctx, opciones(cultivos)), "defecto": defecto}


def filtro_campania(ctx):
    """El periodo vive en la barra verde de la cabecera (zona `periodo`) y en chips cortos.

    `corto` es el rotulo del chip: "24/25" en vez de "2024/25". Entran las diez campañas de la
    ventana en una fila sin apretarlas, que es como esta en el mockup.
    """
    return {"id": "campania", "etiqueta": "Campaña", "zona": "periodo",
            "opciones": [{"v": c, "t": c, "corto": c[2:4] + "/" + c[5:7]} for c in ctx.ventana],
            "defecto": ctx.campania_defecto}


def filtro_variable(ctx, variables):
    return {"id": "variable", "etiqueta": "Variable",
            "opciones": opciones(variables, ETIQUETA_VARIABLE), "defecto": variables[0]}


def filtro_geo(ctx):
    valores = ["provincia"] + ctx.hechos.deptos
    etiquetas = {"provincia": "Total provincia"}
    for geo in ctx.hechos.deptos:
        etiquetas[geo] = ctx.hechos.nombre[geo]
    return {"id": "geo", "etiqueta": "Ámbito", "opciones": opciones(valores, etiquetas),
            "defecto": "provincia"}


def filtro_departamento(ctx):
    etiquetas = {geo: ctx.hechos.nombre[geo] for geo in ctx.hechos.deptos}
    return {"id": "departamento", "etiqueta": "Departamento",
            "opciones": opciones(ctx.hechos.deptos, etiquetas),
            "defecto": ctx.departamento_defecto}


def departamento_de_mayor_produccion(ctx):
    """Default de las vistas por departamento: el de mas produccion de la ultima campaña.

    Se calcula, no se hardcodea: si cambia el dato, cambia el default. Cualquier otro criterio
    (el primero alfabetico) abriria la pagina en un departamento sin interes.
    """
    hechos = ctx.hechos
    totales = []
    for geo in hechos.deptos:
        suma = 0.0
        for (otro, campania, cultivo), medidas in hechos.sde_depto.items():
            if otro != geo or campania != ctx.campania_defecto:
                continue
            if hechos.rol.get(cultivo) not in ("agregado", "simple"):
                continue
            valor, _ = valor_util(medidas, "produccion_tn")
            suma += valor or 0.0
        totales.append((geo, hechos.nombre[geo], suma))
    return ordenar_desc(totales)[0][0]


def filtro_estacion(ctx, valores):
    return {"id": "estacion", "etiqueta": "Temporada",
            "opciones": opciones(valores, ESTACIONES), "defecto": valores[0]}


# ===========================================================================
# Calculos reutilizables
# ===========================================================================
def serie_por_campania(ctx, geo, cultivo, medida, campanias):
    valores, estados = [], []
    for campania in campanias:
        medidas = ctx.hechos.medidas(geo, campania, cultivo)
        valor, estado = valor_util(medidas, medida)
        valores.append(valor)
        estados.append(estado)
    return valores, estados


def extremos(valores):
    """Primer y ultimo valor no nulo, con la distancia en intervalos entre ellos."""
    indices = [i for i, v in enumerate(valores) if v is not None]
    if len(indices) < 2:
        return None
    primero, ultimo = indices[0], indices[-1]
    return valores[primero], valores[ultimo], ultimo - primero


def variacion_total(valores):
    datos = extremos(valores)
    if not datos or datos[0] == 0:
        return None
    return datos[1] / datos[0] - 1


def variacion_anual_promedio(valores):
    datos = extremos(valores)
    if not datos or datos[0] <= 0 or datos[1] <= 0 or datos[2] == 0:
        return None
    return (datos[1] / datos[0]) ** (1.0 / datos[2]) - 1


def texto_variacion(valor):
    if valor is None:
        return "S/D"
    return pr.fmt_pct(valor * 100, 1, signo=True)




def puestos(pares):
    """pares: [(clave, valor)] ya ordenados desc. Competition ranking: empate = mismo puesto."""
    salida, anterior, puesto = {}, None, 0
    for i, (clave, valor) in enumerate(pares, start=1):
        if valor != anterior:
            puesto = i
            anterior = valor
        salida[clave] = puesto
    return salida


def ordenar_desc(items):
    """items: [(clave, nombre, valor)]. Desempata por nombre para que sea deterministico."""
    return sorted(items, key=lambda t: (-t[2], pr.clave_alfabetica(t[1])))


# ===========================================================================
# VISTAS
# ===========================================================================
def url_de_vista(ctx, slug, consulta=""):
    """URL absoluta de la pagina de una vista, con la consulta pegada al final.

    Las fichas que abre el clic en el mapa eran relativas ("x.html?departamento="). Se
    escriben absolutas (con el prefijo del sitio), buscando la seccion en site/navegacion.yaml.
    """
    for seccion in ctx.navegacion["secciones"]:
        slugs = [v for g in seccion["grupos"] for v in g["vistas"]]
        slugs += seccion.get("vistas_sueltas") or []
        if slug in slugs:
            return "%s/%s/%s%s" % (PREFIJO, seccion["url"], slug, consulta)
    if slug in ctx.navegacion["privadas"]["vistas"]:
        return "%s/_privado/%s%s" % (PREFIJO, slug, consulta)
    raise pr.ErrorDeProtocolo(
        "La vista %s no esta en ninguna seccion de site/navegacion.yaml" % slug)


def vista_base(ctx, spec, template, filtros, notas_extra=()):
    return {
        "slug": spec["slug_vista"],
        "tipo": spec["tipo"],
        "template": template,
        "titulo": spec["titulo"],
        "subtitulo_pagina": limpiar(spec["subtitulo"]),
        "filtros": filtros,
        "combos": {},
        "notas": ctx.notas_de(spec, notas_extra),
        "advertencias": [],
        "enlaces": [],
        "publicable": spec.get("publicable", True) is not False,
        "motivo_reserva": None,
        "spec": spec,
    }


def clave_de(vista, valores):
    return "|".join(str(valores[f["id"]]) for f in vista["filtros"])


def defaults_de(vista):
    return {f["id"]: f["defecto"] for f in vista["filtros"]}


# --------------------------------------------------------------------------
# 09-cultivo-mapa-sup-sembrada  (mapa + ranking vinculado)
# --------------------------------------------------------------------------
def construir_mapa(ctx, spec):
    hechos = ctx.hechos
    cultivos = cultivos_visibles(ctx)
    variables = spec["variables"]
    vista = vista_base(ctx, spec, "mapa.html", [
        filtro_cultivo(ctx, cultivos, spec["defaults"]["cultivo"]),
        filtro_campania(ctx),
        filtro_variable(ctx, variables),
    ])
    vista["particion"] = "cultivo"      # 600 combinaciones: el JSON se parte por cultivo
    vista["enlaces"] = [
        {"texto": "Ver todas las campañas", "href": "09-cultivo-evolucion-sup-sembrada.html"},
        {"texto": "Ranking completo", "href": "09-ranking-cultivo-produccion.html"},
    ]
    pie = ctx.pie(spec)
    advertencia = limpiar(ctx.protocolo["mapa"]["escala"]["advertencia_obligatoria_en_pantalla"]["texto"])
    geojson = GEOJSON

    nombres_mapa = dict(hechos.nombre)
    for geo_id, nombre in nombres_extra_geojson().items():
        nombres_mapa.setdefault(geo_id, nombre)
    todos_los_deptos = sorted(nombres_mapa_solo_deptos(nombres_mapa))

    for cultivo in cultivos:
        etiqueta_cultivo = hechos.cultivo_para_titulo(cultivo)
        for campania in ctx.ventana:
            for variable in variables:
                valores_filtro = {"cultivo": cultivo, "campania": campania, "variable": variable,
                                  "cultivo_para_titulo": etiqueta_cultivo}
                deptos, con_dato = [], []
                for geo in todos_los_deptos:
                    medidas = hechos.medidas(geo, campania, cultivo)
                    valor, estado = valor_util(medidas, variable)
                    fila = {"id": geo, "nombre": nombres_mapa[geo], "estado": estado, "v": valor}
                    fila["tooltip"] = tooltip_departamento(ctx, medidas)
                    deptos.append(fila)
                    if valor is not None:
                        con_dato.append((geo, nombres_mapa[geo], valor))
                if not con_dato:
                    continue
                escala = pr.quintiles([v for _, _, v in con_dato])
                rampa = ctx.colores.rampa(variable)
                for fila in deptos:
                    if fila["v"] is None:
                        fila["color"] = ctx.colores.sin_dato
                        fila["borde"] = ctx.protocolo["mapa"]["sin_dato"]["borde"]
                    else:
                        clase = pr.clase_de(fila["v"], escala["cortes"])
                        fila["color"] = rampa[min(clase, len(rampa)) - 1]

                ordenados = ordenar_desc(con_dato)
                puesto_de = puestos([(g, v) for g, _, v in ordenados])
                total_medidas = hechos.sde_prov.get((campania, cultivo)) or {}
                total_valor, _ = valor_util(total_medidas, variable)

                elemento_mapa = {
                    "clase": "mapa",
                    "titulo": ctx.titulo(spec, valores_filtro),
                    "subtitulo": ctx.subtitulo_unidad(UNIDAD[variable]),
                    "unidad": UNIDAD[variable],
                    "pie": pie,
                    "geojson": geojson,
                    "aspecto": aspecto_mapa(), "relacion": relacion_mapa(),
                    "advertencia": advertencia,
                    "deptos": [{"id": f["id"], "nombre": f["nombre"], "v": f["v"],
                                "color": f["color"], "borde": f.get("borde"),
                                "tooltip": f["tooltip"]} for f in deptos],
                    "leyenda": leyenda_mapa(ctx, deptos, escala, variable, rampa),
                    # JC f16: al hacer clic en un departamento se abre su ficha.
                    "ficha": url_de_vista(ctx, "09-departamento-ficha-cultivos",
                                          "?departamento="),
                    "total": ("Total de la provincia: %s %s"
                              % (ctx.precision.texto(total_valor, variable, "provincia"),
                                 UNIDAD[variable])) if total_valor is not None
                             else "Total de la provincia: sin dato informado",
                }
                filas_tabla = []
                for geo, nombre, valor in ordenados:
                    filas_tabla.append({
                        "id": geo,
                        "celdas": ["%d°" % puesto_de[geo], nombre,
                                   ctx.precision.texto(valor, variable, "departamento"),
                                   participacion_texto(valor, total_valor)],
                    })
                sin_dato = [f["nombre"] for f in deptos if f["v"] is None]
                elemento_tabla = {
                    "clase": "tabla",
                    "titulo": ctx.titulo(spec, valores_filtro, tipo="ranking", grafico=None),
                    "subtitulo": ctx.subtitulo_unidad(UNIDAD[variable]),
                    "unidad": UNIDAD[variable],
                    "pie": pie,
                    "columnas": [{"etiqueta": "Puesto", "num": False},
                                 {"etiqueta": "Departamento", "num": False},
                                 {"etiqueta": ETIQUETA_COLUMNA[variable], "num": True},
                                 {"etiqueta": "% de la provincia", "num": True}],
                    "filas": filas_tabla,
                    "nota": nota_sin_dato(sin_dato),
                }
                clave = "|".join([cultivo, campania, variable])
                vista["combos"][clave] = {"elementos": [elemento_mapa, elemento_tabla]}
    return vista


def nombres_extra_geojson():
    """Departamentos que estan en el mapa pero no en dim_geo (no tienen ni una fila de datos).

    Hoy es SALAVINA. Se dibuja igual, en gris: un hueco en el mapa se lee como un error de la
    provincia y no como ausencia de dato. El nombre se toma del GeoJSON del IGN y se escribe con
    el mismo criterio que dim_geo (mayusculas, sin tildes).
    """
    ruta = os.path.join(DIR_CONFIGS, "dims", "sde-departamentos.geojson")
    with open(ruta, encoding="utf-8") as f:
        geo = json.load(f)
    salida = {}
    for feature in geo["features"]:
        propiedades = feature["properties"]
        salida[propiedades["geo_id"]] = sin_tildes_mayuscula(propiedades["nombre"])
    return salida


def sin_tildes_mayuscula(texto):
    plano = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in plano if not unicodedata.combining(c)).upper()


_ASPECTO_MAPA = None
_RELACION_MAPA = None
_EXTREMOS_GEOJSON = None


def _extremos_geojson():
    """(min_lon, max_lon), (min_lat, max_lat) del GeoJSON de la provincia."""
    global _EXTREMOS_GEOJSON
    if _EXTREMOS_GEOJSON is None:
        ruta = os.path.join(DIR_CONFIGS, "dims", "sde-departamentos.geojson")
        with open(ruta, encoding="utf-8") as f:
            geo = json.load(f)
        lons, lats = [], []

        def juntar(coordenadas):
            if isinstance(coordenadas[0], (int, float)):
                lons.append(coordenadas[0])
                lats.append(coordenadas[1])
            else:
                for parte in coordenadas:
                    juntar(parte)

        for feature in geo["features"]:
            juntar(feature["geometry"]["coordinates"])
        _EXTREMOS_GEOJSON = ((min(lons), max(lons)), (min(lats), max(lats)))
    return _EXTREMOS_GEOJSON


def aspecto_mapa():
    """Factor de aspecto para que el mapa se dibuje con la proporcion geografica correcta
    (JC, tercera tanda: "El mapa es una miniatura y está deformado").

    Es el coseno de la latitud media de la provincia, calculado del propio GeoJSON (nada
    hardcodeado a SDE): a esa latitud, un grado de longitud mide cos(lat) de lo que mide un
    grado de latitud, y ese es el `aspectScale` que ECharts necesita para no achatar el mapa
    (su default, 0.75, es una aproximacion generica).
    """
    global _ASPECTO_MAPA
    if _ASPECTO_MAPA is None:
        import math
        _, (lat_min, lat_max) = _extremos_geojson()
        _ASPECTO_MAPA = round(math.cos(math.radians((lat_min + lat_max) / 2.0)), 3)
    return _ASPECTO_MAPA


def relacion_mapa():
    """Relacion ancho/alto del mapa dibujado (km/km), para que ocupe todo el panel sin deformarse.

    Es (delta de longitud x coseno de la latitud media) / delta de latitud, del propio GeoJSON.
    La usa el JS para pedirle a ECharts el tamaño exacto que entra en la caja: con el default,
    el mapa se dibujaba bastante mas chico que su panel.
    """
    global _RELACION_MAPA
    if _RELACION_MAPA is None:
        lons, lats = _extremos_geojson()
        ancho = (lons[1] - lons[0]) * aspecto_mapa()
        alto = lats[1] - lats[0]
        _RELACION_MAPA = round(ancho / alto, 3)
    return _RELACION_MAPA


_PAIS = None


def _pais():
    """El mapa base del pais leido una vez: sus extremos y el nombre de cada provincia.

    Es el mismo calculo que `_extremos_geojson` / `aspecto_mapa` / `relacion_mapa` hacen para
    la provincia, sobre el otro archivo. No se reusan aquellas porque guardan su resultado en
    un global: son el encuadre de la provincia, que no cambia.
    """
    global _PAIS
    if _PAIS is None:
        import math
        with open(os.path.join(DIR_CONFIGS, "dims", "pais-provincias.geojson"),
                  encoding="utf-8") as f:
            geo = json.load(f)
        lons, lats, provincias = [], [], []
        for feature in geo["features"]:
            provincias.append({"id": feature["properties"]["geo_id"],
                               "nombre": feature["properties"]["nombre"]})
            for parte in feature["geometry"]["coordinates"]:
                for anillo in parte:
                    for x, y in anillo:
                        lons.append(x)
                        lats.append(y)
        aspecto = round(math.cos(math.radians((min(lats) + max(lats)) / 2.0)), 3)
        _PAIS = {"aspecto": aspecto,
                 "relacion": round((max(lons) - min(lons)) * aspecto
                                   / (max(lats) - min(lats)), 3),
                 "provincias": provincias}
    return _PAIS


_ROTULOS_DEPTOS = None


def _centroide(anillo):
    """Centroide (centro de masa) de un anillo cerrado. Formula del area con signo."""
    a = cx = cy = 0.0
    for i in range(len(anillo) - 1):
        x1, y1 = anillo[i][0], anillo[i][1]
        x2, y2 = anillo[i + 1][0], anillo[i + 1][1]
        cruz = x1 * y2 - x2 * y1
        a += cruz
        cx += (x1 + x2) * cruz
        cy += (y1 + y2) * cruz
    if abs(a) < 1e-12:
        return anillo[0][0], anillo[0][1]
    return cx / (3.0 * a), cy / (3.0 * a)


def _adentro(anillo, punto):
    """Punto adentro del anillo, por el numero de cruces de un rayo horizontal."""
    x, y = punto
    dentro = False
    for i in range(len(anillo) - 1):
        x1, y1 = anillo[i][0], anillo[i][1]
        x2, y2 = anillo[i + 1][0], anillo[i + 1][1]
        if (y1 > y) != (y2 > y):
            corte = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if corte > x:
                dentro = not dentro
    return dentro


def _lejos_del_borde(anillo, punto):
    """Distancia (en grados, al cuadrado) del punto al vertice mas cercano del anillo. Sirve
    para elegir el punto mas 'adentro' de los candidatos, no para medir nada."""
    return min((x - punto[0]) ** 2 + (y - punto[1]) ** 2 for x, y in anillo)


def rotulos_departamentos():
    """Donde va escrito el nombre de cada departamento sobre el mapa: [{id, nombre, punto}].

    Existe desde el 21-nov-2026, cuando la division departamental paso a dibujarse ENCIMA de
    las capas de area (antes quedaba tapada por ellas). Los nombres los dibujaba el componente
    `geo` de ECharts, que calcula solo donde ponerlos; al pasarlos a una serie propia hay que
    decirle el punto, y se calcula aca -una vez, en el build- y no en el navegador, que es la
    regla de la casa: el pipeline compone, el sitio dibuja.

    El punto es el CENTROIDE del anillo mas grande del departamento. Un departamento con forma
    de ele puede tener su centroide afuera, asi que se verifica uno por uno y, si cae afuera,
    se busca en una grilla el punto interior mas alejado del borde. Si aun asi no hubiera
    ninguno, CORTA: un nombre dibujado sobre el departamento vecino es peor que no publicar.
    """
    global _ROTULOS_DEPTOS
    if _ROTULOS_DEPTOS is not None:
        return _ROTULOS_DEPTOS
    ruta = os.path.join(DIR_CONFIGS, "dims", "sde-departamentos.geojson")
    with open(ruta, encoding="utf-8") as f:
        geo = json.load(f)
    salida = []
    for feature in geo["features"]:
        props = feature["properties"]
        geometria = feature["geometry"]
        piezas = (geometria["coordinates"] if geometria["type"] == "MultiPolygon"
                  else [geometria["coordinates"]])
        anillos = [parte[0] for parte in piezas if parte and len(parte[0]) > 3]
        if not anillos:
            raise pr.ErrorDeProtocolo(
                "El departamento %s del GeoJSON no tiene un anillo dibujable." % props["geo_id"])
        anillo = max(anillos, key=lambda a: abs(sum(
            a[i][0] * a[i + 1][1] - a[i + 1][0] * a[i][1] for i in range(len(a) - 1))))
        punto = _centroide(anillo)
        if not _adentro(anillo, punto):
            lons = [x for x, _ in anillo]
            lats = [y for _, y in anillo]
            paso_x = (max(lons) - min(lons)) / 40.0
            paso_y = (max(lats) - min(lats)) / 40.0
            candidatos = [(min(lons) + paso_x * i, min(lats) + paso_y * j)
                          for i in range(1, 40) for j in range(1, 40)]
            adentro = [c for c in candidatos if _adentro(anillo, c)]
            if not adentro:
                raise pr.ErrorDeProtocolo(
                    "No se encontro donde escribir el nombre del departamento %s."
                    % props["geo_id"])
            punto = max(adentro, key=lambda c: _lejos_del_borde(anillo, c))
        salida.append({"id": props["geo_id"], "nombre": props["nombre"],
                       "punto": [round(punto[0], 5), round(punto[1], 5)]})
    _ROTULOS_DEPTOS = salida
    return _ROTULOS_DEPTOS


def nombres_mapa_solo_deptos(nombres):
    return [g for g in nombres if len(g) == 5 and g.startswith("86")]


def tooltip_departamento(ctx, medidas):
    filas = []
    for medida in MEDIDAS:
        valor, estado = valor_util(medidas, medida)
        if valor is None:
            filas.append([ETIQUETA_COLUMNA[medida], DISPLAY_ESTADO[estado] or "S/D"])
        else:
            filas.append([ETIQUETA_COLUMNA[medida],
                          ctx.precision.texto(valor, medida, "departamento")])
    return filas


def plantillas_de_tramo(ctx):
    """Las tres plantillas de rotulo de la escala del mapa (protocolo, bloque mapa.leyenda)."""
    leyenda = ctx.protocolo["mapa"]["leyenda"]
    return {"entre": leyenda["plantilla_de_clase"],
            "mas": leyenda["plantilla_clase_mas_alta"],
            "menos": leyenda["plantilla_clase_mas_baja"]}


def clases_de_la_escala(ctx, deptos, escala, rampa, con_conteo=True):
    """Las clases de la escala del mapa, de la mas alta a la mas baja, con color y rotulo.

    Los rotulos son los CINCO TRAMOS CONTIGUOS que pidio JC el 30-sep-2026 (protocolo,
    mapa.leyenda): los limites salen redondeados de pr.tramos_de_escala y el limite entre dos
    clases es uno solo, compartido, asi que la leyenda no tiene huecos. El calculo de los
    quintiles y la clase de cada departamento NO pasan por aca: ya vienen resueltos con los
    valores reales.

    La entrada "Sin datos" va siempre al final, con su color, si hay al menos un departamento
    sin dato (protocolo, mapa.sin_dato).
    """
    por_clase = {}
    for fila in deptos:
        if fila["v"] is None:
            continue
        por_clase.setdefault(pr.clase_de(fila["v"], escala["cortes"]), []).append(fila["v"])

    clases = []
    for tramo in pr.tramos_de_escala(por_clase, plantillas_de_tramo(ctx)):
        entrada = {"color": rampa[min(tramo["clase"], len(rampa)) - 1], "texto": tramo["texto"]}
        if con_conteo:
            entrada["conteo"] = "(%d)" % len(por_clase[tramo["clase"]])
        clases.append(entrada)

    sin_dato = [f for f in deptos if f["v"] is None]
    if sin_dato:
        entrada = {"color": ctx.colores.sin_dato,
                   "texto": ctx.protocolo["mapa"]["sin_dato"]["etiqueta_en_leyenda"]}
        if con_conteo:
            entrada["conteo"] = "(%d)" % len(sin_dato)
        clases.append(entrada)
    return clases


def leyenda_mapa(ctx, deptos, escala, variable, rampa):
    """La leyenda del mapa de la vista de detalle: encabezado con la unidad y los 5 tramos."""
    return {"encabezado": NOMBRE_EJE[UNIDAD[variable]],
            "clases": clases_de_la_escala(ctx, deptos, escala, rampa)}


def escala_del_panel_mapa(ctx, deptos, escala, rampa, unidad):
    """La escala que va DEBAJO del mapa en el tablero, en la forma que dibuja JC.

    Hasta el 30-sep-2026 era una barra de degrade de 0 al maximo. Eso es justo lo que JC
    rechazo: "la escala del mapa no dice nada". El mapa se pinta en cinco clases discretas, asi
    que un degrade continuo de 0 al maximo no describe ni los colores ni los cortes.

    Ahora son las CINCO MUESTRAS de su maqueta (hoja "Agri 1", imagen bajo el mapa): un
    cuadradito por clase con su tramo debajo, de la mas oscura a la mas clara, y la unidad una
    sola vez al final del rotulo. Sin conteos: la tira es horizontal y angosta, y el conteo por
    clase se sigue viendo en la leyenda de la vista de detalle.
    """
    tramos = clases_de_la_escala(ctx, deptos, escala, rampa, con_conteo=False)
    return {"unidad": unidad, "tramos": tramos}


def participacion_texto(valor, total):
    if valor is None or not total:
        return "S/D"
    return pr.fmt_pct(valor / total * 100, 1)


def nota_sin_dato(nombres):
    if not nombres:
        return ""
    return ("Sin datos de este cultivo en esta campaña: %s. No informar no es lo mismo que "
            "producir cero, por eso no entran al ranking ni al cálculo de la escala."
            % pr.unir_lista(sorted(nombres, key=pr.clave_alfabetica),
                            {"separador_lista": ", ", "ultimo_de_lista": " y "}))


# --------------------------------------------------------------------------
# Series
# --------------------------------------------------------------------------
def construir_evolucion_simple(ctx, spec):
    """09-cultivo-evolucion-sup-sembrada: barras de una sola medida."""
    hechos = ctx.hechos
    cultivos = cultivos_visibles(ctx)
    medida = spec["variables"][0]
    vista = vista_base(ctx, spec, "serie.html", [
        filtro_cultivo(ctx, cultivos, spec["defaults"]["cultivo"]),
        filtro_geo(ctx),
    ], notas_extra=("estimacion-departamental",))
    pie = ctx.pie(spec)
    for cultivo in cultivos:
        etiqueta = hechos.cultivo_para_titulo(cultivo)
        for geo in ["provincia"] + hechos.deptos:
            valores, estados = serie_por_campania(ctx, geo, cultivo, medida, ctx.ventana)
            if all(v is None for v in valores):
                continue
            nivel = hechos.nivel(geo)
            textos, extras = [], []
            anterior = None
            for valor in valores:
                textos.append(ctx.precision.texto(valor, medida, nivel))
                if valor is not None and anterior:
                    extras.append(texto_variacion(valor / anterior - 1))
                else:
                    extras.append("")
                if valor is not None:
                    anterior = valor
            elemento = {
                "clase": "grafico",
                "titulo": ctx.titulo(spec, {"cultivo": cultivo, "geo": geo,
                                            "cultivo_para_titulo": etiqueta}, ctx.ventana),
                "subtitulo": limpiar(spec["subtitulo"]),
                "unidad": UNIDAD[medida],
                "pie": pie,
                "grafico": spec["grafico"],
                "x": list(ctx.ventana),
                "series": [{"nombre": ETIQUETA_VARIABLE[medida], "tipo": "bar",
                            "color": ctx.colores.solido(medida), "eje": 0, "apilado": False,
                            "v": valores, "t": textos, "extra": extras}],
                "eje": ctx.eje(valores, UNIDAD[medida]),
                "eje2": None,
                "resumen": [
                    {"etiqueta": "Variación del período", "valor": texto_variacion(variacion_total(valores))},
                    {"etiqueta": "Var. anual promedio", "valor": texto_variacion(variacion_anual_promedio(valores))},
                ],
                "nota": "",
            }
            vista["combos"]["|".join([cultivo, geo])] = {"elementos": [elemento]}
    return vista


def construir_evolucion_doble(ctx, spec):
    """09-cultivo-evolucion-prod-rendimiento: barras de produccion + linea de rendimiento."""
    hechos = ctx.hechos
    cultivos = cultivos_visibles(ctx)
    vista = vista_base(ctx, spec, "serie.html", [
        filtro_cultivo(ctx, cultivos, spec["defaults"]["cultivo"]),
        filtro_geo(ctx),
    ], notas_extra=("estimacion-departamental",))
    pie = ctx.pie(spec)
    for cultivo in cultivos:
        etiqueta = hechos.cultivo_para_titulo(cultivo)
        for geo in ["provincia"] + hechos.deptos:
            produccion, _ = serie_por_campania(ctx, geo, cultivo, "produccion_tn", ctx.ventana)
            rendimiento, _ = serie_por_campania(ctx, geo, cultivo, "rendimiento_kg_ha", ctx.ventana)
            if all(v is None for v in produccion) and all(v is None for v in rendimiento):
                continue
            nivel = hechos.nivel(geo)
            eje_izq = ctx.eje(produccion, "tn")
            intervalos = len(eje_izq["etiquetas"]) - 1
            eje_der = ctx.eje_secundario(rendimiento, "kg/ha", intervalos)
            elemento = {
                "clase": "grafico",
                "titulo": ctx.titulo(spec, {"cultivo": cultivo, "geo": geo,
                                            "cultivo_para_titulo": etiqueta}, ctx.ventana),
                "subtitulo": limpiar(spec["subtitulo"]),
                "unidad": ["tn", "kg/ha"],
                "pie": pie,
                "grafico": spec["grafico"],
                "x": list(ctx.ventana),
                "series": [
                    {"nombre": "Producción", "tipo": "bar", "eje": 0, "apilado": False,
                     "color": ctx.colores.solido("produccion_tn"), "v": produccion,
                     "t": [ctx.precision.texto(v, "produccion_tn", nivel) + " tn" for v in produccion],
                     "extra": [""] * len(produccion)},
                    {"nombre": "Rendimiento", "tipo": "line", "eje": 1, "apilado": False,
                     "color": ctx.colores.solido("rendimiento_kg_ha"), "v": rendimiento,
                     "t": [ctx.precision.texto(v, "rendimiento_kg_ha", nivel) + " kg/ha" for v in rendimiento],
                     "extra": [""] * len(rendimiento)},
                ],
                "eje": eje_izq,
                "eje2": eje_der,
                "resumen": [
                    {"etiqueta": "Variación del período", "valor": texto_variacion(variacion_total(produccion))},
                    {"etiqueta": "Var. anual promedio", "valor": texto_variacion(variacion_anual_promedio(produccion))},
                    {"etiqueta": "Variación del rendimiento entre extremos",
                     "valor": texto_variacion(variacion_total(rendimiento))},
                    {"etiqueta": "Var. anual promedio del rendimiento",
                     "valor": texto_variacion(variacion_anual_promedio(rendimiento))},
                ],
                "nota": "",
            }
            vista["combos"]["|".join([cultivo, geo])] = {"elementos": [elemento]}
    return vista


def construir_evolucion_cosecha_produccion(ctx, spec):
    """09-cultivo-evolucion-cosecha-produccion: el grafico de lineas del mockup de JC.

    Dos lineas (superficie cosechada + produccion) sobre dos ejes con la misma cantidad de
    intervalos: JC las dibuja sobre un eje unico "Millones" pese a ser ha y tn, y esa
    ambiguedad esta preguntada (backlog 31). Mientras tanto, eje secundario del protocolo.
    """
    hechos = ctx.hechos
    cultivos = cultivos_visibles(ctx)
    vista = vista_base(ctx, spec, "serie.html", [
        filtro_cultivo(ctx, cultivos, spec["defaults"]["cultivo"]),
        filtro_geo(ctx),
    ], notas_extra=("estimacion-departamental",))
    pie = ctx.pie(spec)
    for cultivo in cultivos:
        etiqueta = hechos.cultivo_para_titulo(cultivo)
        for geo in ["provincia"] + hechos.deptos:
            cosechada, _ = serie_por_campania(ctx, geo, cultivo, "sup_cosechada_ha", ctx.ventana)
            produccion, _ = serie_por_campania(ctx, geo, cultivo, "produccion_tn", ctx.ventana)
            if all(v is None for v in cosechada) and all(v is None for v in produccion):
                continue
            nivel = hechos.nivel(geo)
            eje_izq = ctx.eje(cosechada, "ha")
            eje_der = ctx.eje_secundario(produccion, "tn", len(eje_izq["etiquetas"]) - 1)
            # Mouseover del spec: la variacion de la produccion contra la campaña anterior.
            extras_produccion, anterior = [], None
            for valor in produccion:
                if valor is not None and anterior:
                    extras_produccion.append(texto_variacion(valor / anterior - 1))
                else:
                    extras_produccion.append("")
                if valor is not None:
                    anterior = valor
            elemento = {
                "clase": "grafico",
                "titulo": ctx.titulo(spec, {"cultivo": cultivo, "geo": geo,
                                            "cultivo_para_titulo": etiqueta}, ctx.ventana),
                "subtitulo": limpiar(spec["subtitulo"]),
                "unidad": ["ha", "tn"],
                "pie": pie,
                "grafico": spec["grafico"],
                "x": list(ctx.ventana),
                "series": [
                    {"nombre": "Superficie cosechada", "tipo": "line", "eje": 0,
                     "apilado": False, "color": ctx.colores.solido("sup_cosechada_ha"),
                     "v": cosechada,
                     "t": [ctx.precision.texto(v, "sup_cosechada_ha", nivel) + " ha"
                           for v in cosechada],
                     "extra": [""] * len(cosechada)},
                    {"nombre": "Producción", "tipo": "line", "eje": 1, "apilado": False,
                     "color": ctx.colores.solido("produccion_tn"), "v": produccion,
                     "t": [ctx.precision.texto(v, "produccion_tn", nivel) + " tn"
                           for v in produccion],
                     "extra": extras_produccion},
                ],
                "eje": eje_izq,
                "eje2": eje_der,
                "resumen": [
                    {"etiqueta": "Variación de la producción",
                     "valor": texto_variacion(variacion_total(produccion))},
                    {"etiqueta": "Var. anual promedio",
                     "valor": texto_variacion(variacion_anual_promedio(produccion))},
                    {"etiqueta": "Variación de la cosecha",
                     "valor": texto_variacion(variacion_total(cosechada))},
                    {"etiqueta": "Var. anual promedio de la cosecha",
                     "valor": texto_variacion(variacion_anual_promedio(cosechada))},
                ],
                "nota": "",
            }
            vista["combos"]["|".join([cultivo, geo])] = {"elementos": [elemento]}
    return vista


def construir_cartera_participacion(ctx, spec):
    """09-cartera-participacion-produccion: el anillo del mockup de JC, como vista completa.

    La UNICA participacion de la base que junta verano e invierno, y es legal porque es
    produccion en toneladas y va rotulada "(fina y gruesa)" (formato_v1.agregacion). Top 5 +
    Resto, sobre las filas provinciales de la fuente.
    """
    hechos = ctx.hechos
    vista = vista_base(ctx, spec, "torta.html", [filtro_campania(ctx)])
    pie = ctx.pie(spec)
    # AGREGADO: la participacion se calcula sobre TODOS los cultivos con datos, tambien los
    # que no tienen chip (Lenteja, Alpiste), que caen adentro de "Resto". Universo_visible
    # recorta lo elegible, nunca la cuenta.
    cultivos = cultivos_con_datos(ctx)
    for campania in ctx.ventana:
        # Suma departamental, no fila provincial: 'Poroto total' no tiene fila 'Total
        # provincia' en la fuente y quedaria fuera de la participacion. Asi contado, la
        # participacion de soja 2024/25 da 48,1%, igual que el anillo del mockup de JC
        # (la verificacion que exige el propio spec).
        partes = []
        for cultivo in cultivos:
            valor = total_provincia_cultivos(ctx, campania, [cultivo], "produccion_tn")
            if valor:
                partes.append((cultivo, valor))
        if not partes:
            continue
        partes.sort(key=lambda t: (-t[1], pr.clave_alfabetica(t[0])))
        total = sum(v for _, v in partes)
        principales = partes[:spec["top_n"]]
        resto = partes[spec["top_n"]:]
        porciones = [
            {"n": hechos.cultivo_para_titulo(cultivo), "v": valor,
             "t": ctx.precision.texto(valor, "produccion_tn", "provincia") + " tn",
             "pct": pr.fmt_pct(valor / total * 100, 1),
             "color": ctx.color_cultivo[cultivo]}
            for cultivo, valor in principales]
        nota = ("Única participación de la base que junta verano e invierno: es producción en "
                "toneladas, que sí se puede sumar entre estaciones.")
        if resto:
            suma_resto = sum(v for _, v in resto)
            porciones.append({
                "n": spec["resto"], "v": suma_resto,
                "t": ctx.precision.texto(suma_resto, "produccion_tn", "provincia") + " tn",
                "pct": pr.fmt_pct(suma_resto / total * 100, 1),
                "color": ctx.theme["colores"]["texto_apoyo"]})
            nota += " «%s» agrupa los %d cultivos restantes." % (spec["resto"], len(resto))
        elemento = {
            "clase": "grafico",
            "titulo": ctx.titulo(spec, {"campania": campania}),
            "subtitulo": "En porcentaje de la producción total de la campaña, cultivos de "
                         "verano e invierno juntos",
            "unidad": "%",
            "pie": pie,
            "grafico": spec.get("grafico"),
            "vacio": False,
            "leyenda_vacia": "",
            "porciones": porciones,
            "total": "Producción total (fina y gruesa): %s tn"
                     % ctx.precision.texto(total, "produccion_tn", "provincia"),
            "nota": nota,
        }
        vista["combos"][campania] = {"elementos": [elemento]}
    return vista


def construir_cartera(ctx, spec, porcentual):
    """09-cartera-evolucion-absoluta / -porcentual: barras apiladas por cultivo."""
    hechos = ctx.hechos
    variables = spec["universo"]["variables_habilitadas"]
    vista = vista_base(ctx, spec, "serie.html", [
        filtro_estacion(ctx, ["verano", "invierno"]),
        filtro_geo(ctx),
        filtro_variable(ctx, variables),
    ], notas_extra=("estimacion-departamental",))
    pie = ctx.pie(spec)
    # El TOTAL de la pila (el denominador de las participaciones y el eje) se calcula sobre
    # TODOS los cultivos con datos: es un agregado y los agregados no se recortan
    # (formato_v1.selectores.cultivo.universo_visible). Como serie DIBUJADA solo entran los
    # del catalogo de JC (`visibles`): un cultivo fuera del catalogo suma al total pero no
    # aparece como barra propia, asi los porcentajes de los demas no cambian.
    cultivos = cultivos_con_datos(ctx)
    visibles = set(cultivos_visibles(ctx))
    por_estacion = {}
    for cultivo in cultivos:
        por_estacion.setdefault(hechos.estacion.get(cultivo, "verano"), []).append(cultivo)

    for estacion in ["verano", "invierno"]:
        lista = por_estacion.get(estacion, [])
        for geo in ["provincia"] + hechos.deptos:
            for variable in variables:
                nivel = hechos.nivel(geo)
                series, totales = [], [0.0] * len(ctx.ventana)
                crudos = {}
                for cultivo in lista:
                    valores, _ = serie_por_campania(ctx, geo, cultivo, variable, ctx.ventana)
                    if all(v is None for v in valores):
                        continue
                    crudos[cultivo] = valores
                    for i, valor in enumerate(valores):
                        totales[i] += valor or 0.0
                if not crudos:
                    continue
                for cultivo in sorted(crudos, key=pr.clave_alfabetica):
                    if cultivo not in visibles:
                        continue
                    valores = crudos[cultivo]
                    if porcentual:
                        graficados = [None if v is None or not totales[i] else v / totales[i] * 100
                                      for i, v in enumerate(valores)]
                        textos = [pr.fmt_pct(v, 1) if v is not None else "S/D" for v in graficados]
                        extras = [ctx.precision.texto(v, variable, nivel) + " " + UNIDAD[variable]
                                  if v is not None else "" for v in valores]
                    else:
                        graficados = valores
                        textos = [ctx.precision.texto(v, variable, nivel) + " " + UNIDAD[variable]
                                  for v in valores]
                        extras = [None if not totales[i] or v is None
                                  else pr.fmt_pct(v / totales[i] * 100, 1)
                                  for i, v in enumerate(valores)]
                        extras = [e or "" for e in extras]
                    series.append({"nombre": cultivo, "tipo": "bar", "eje": 0, "apilado": True,
                                   "color": ctx.color_cultivo[cultivo], "v": graficados,
                                   "t": textos, "extra": extras})
                if not series:
                    continue
                if porcentual:
                    eje = ctx._con_etiquetas(pr.marcas_eje(0, 100), "%", 0, "%")
                    subtitulo = limpiar(spec["subtitulo"])
                else:
                    eje = ctx.eje(totales, UNIDAD[variable])
                    subtitulo = ctx.subtitulo_unidad(UNIDAD[variable])
                elemento = {
                    "clase": "grafico",
                    "titulo": ctx.titulo(spec, {"estacion": estacion, "geo": geo,
                                                "variable": variable}, ctx.ventana),
                    "subtitulo": subtitulo,
                    "unidad": "%" if porcentual else UNIDAD[variable],
                    "pie": pie,
                    "grafico": spec["grafico"],
                    "x": list(ctx.ventana),
                    "series": series,
                    "eje": eje,
                    "eje2": None,
                    "resumen": [],
                    "nota": nota_provisorios(ctx, [s["nombre"] for s in series]),
                }
                vista["combos"]["|".join([estacion, geo, variable])] = {"elementos": [elemento]}
    return vista


def nota_provisorios(ctx, cultivos):
    provisorios = sorted([c for c in cultivos if c in ctx.hechos.estacion_provisoria],
                         key=pr.clave_alfabetica)
    if not provisorios:
        return ""
    return ("Clasificación de temporada provisoria, a confirmar por Juan Carlos Antuña: %s."
            % pr.unir_lista(provisorios, {"separador_lista": ", ", "ultimo_de_lista": " y "}))


def construir_detalle_componentes(ctx, spec):
    """09-cultivo-detalle-componentes: la unica vista con cultivos rol `componente`."""
    hechos = ctx.hechos
    grupos = spec["grupos_habilitados"]
    variables = spec["variables"]
    etiquetas_grupo = {g["grupo"]: g["grupo"] for g in grupos}
    vista = vista_base(ctx, spec, "serie.html", [
        {"id": "cultivo_grupo", "etiqueta": "Cultivo",
         "opciones": opciones([g["grupo"] for g in grupos], etiquetas_grupo),
         "defecto": spec["defaults"]["cultivo_grupo"]},
        filtro_geo(ctx),
        filtro_variable(ctx, variables),
    ], notas_extra=("estimacion-departamental",))
    pie = ctx.pie(spec)
    for grupo in grupos:
        campanias = [c for c in ctx.ventana
                     if not grupo.get("desde_campania") or c >= grupo["desde_campania"]]
        componentes = [c for c in grupo["componentes"] if c in hechos.rol]
        for geo in ["provincia"] + hechos.deptos:
            for variable in variables:
                nivel = hechos.nivel(geo)
                crudos, totales = {}, [0.0] * len(campanias)
                for componente in componentes:
                    valores, _ = serie_por_campania(ctx, geo, componente, variable, campanias)
                    if all(v is None for v in valores):
                        continue
                    crudos[componente] = valores
                    for i, valor in enumerate(valores):
                        totales[i] += valor or 0.0
                if not crudos:
                    continue
                series = []
                for componente in sorted(crudos, key=pr.clave_alfabetica):
                    valores = crudos[componente]
                    series.append({
                        "nombre": componente, "tipo": "bar", "eje": 0, "apilado": True,
                        "color": ctx.color_cultivo[componente], "v": valores,
                        "t": [ctx.precision.texto(v, variable, nivel) + " " + UNIDAD[variable]
                              for v in valores],
                        "extra": [pr.fmt_pct(v / totales[i] * 100, 1)
                                  if v is not None and totales[i] else ""
                                  for i, v in enumerate(valores)],
                    })
                elemento = {
                    "clase": "grafico",
                    "titulo": ctx.titulo(spec, {"cultivo_grupo": grupo["grupo"], "geo": geo,
                                                "variable": variable}, campanias),
                    "subtitulo": ctx.subtitulo_unidad(UNIDAD[variable]),
                    "unidad": UNIDAD[variable],
                    "pie": pie,
                    "grafico": spec["grafico"],
                    "x": list(campanias),
                    "series": series,
                    "eje": ctx.eje(totales, UNIDAD[variable]),
                    "eje2": None,
                    "resumen": [],
                    "nota": limpiar(grupo.get("nota_en_pantalla") or ""),
                }
                vista["combos"]["|".join([grupo["grupo"], geo, variable])] = {"elementos": [elemento]}
    return vista


def construir_rendimientos_departamento(ctx, spec):
    """09-departamento-evolucion-rendimientos: lineas + linea punteada de la provincia."""
    hechos = ctx.hechos
    cultivos = cultivos_visibles(ctx)
    ultima = ctx.campania_defecto
    principales = {}
    for geo in hechos.deptos:
        ordenados = ordenar_desc([
            (c, c, (hechos.medidas(geo, ultima, c) or {}).get("sup_sembrada_ha") or 0.0)
            for c in cultivos])
        principales[geo] = [c for c, _, v in ordenados if v > 0][:3]

    etiquetas = {"__varios__": "Los 3 principales del departamento"}
    for cultivo in cultivos:
        etiquetas[cultivo] = cultivo
    vista = vista_base(ctx, spec, "serie.html", [
        filtro_departamento(ctx),
        {"id": "cultivo", "etiqueta": "Cultivo",
         "opciones": opciones(["__varios__"] + cultivos, etiquetas), "defecto": "__varios__"},
    ])
    pie = ctx.pie(spec)
    for geo in hechos.deptos:
        for seleccion in ["__varios__"] + cultivos:
            elegidos = principales[geo] if seleccion == "__varios__" else [seleccion]
            elegidos = [c for c in elegidos if c]
            series, todos = [], []
            for cultivo in sorted(elegidos, key=pr.clave_alfabetica):
                valores, _ = serie_por_campania(ctx, geo, cultivo, "rendimiento_kg_ha", ctx.ventana)
                if all(v is None for v in valores):
                    continue
                todos.extend([v for v in valores if v is not None])
                series.append({
                    "nombre": cultivo, "tipo": "line", "eje": 0, "apilado": False,
                    "color": ctx.color_cultivo[cultivo], "v": valores,
                    "t": [ctx.precision.texto(v, "rendimiento_kg_ha", "departamento") + " kg/ha"
                          for v in valores],
                    "extra": [""] * len(valores),
                })
                provincia, _ = serie_por_campania(ctx, "provincia", cultivo,
                                                  "rendimiento_kg_ha", ctx.ventana)
                if any(v is not None for v in provincia):
                    todos.extend([v for v in provincia if v is not None])
                    series.append({
                        "nombre": "%s · provincia" % cultivo, "tipo": "line", "eje": 0,
                        "apilado": False, "punteada": True,
                        "color": ctx.color_cultivo[cultivo], "v": provincia,
                        "t": [ctx.precision.texto(v, "rendimiento_kg_ha", "provincia") + " kg/ha"
                              for v in provincia],
                        "extra": [""] * len(provincia),
                    })
            if not series:
                continue
            valores_depto = series[0]["v"]
            valores_filtro = {"departamento": geo, "cultivo": seleccion,
                              "cultivo_para_titulo": hechos.cultivo_para_titulo(seleccion)
                              if seleccion != "__varios__" else None}
            elemento = {
                "clase": "grafico",
                "titulo": ctx.titulo(spec, valores_filtro, ctx.ventana),
                "subtitulo": limpiar(spec["subtitulo"]),
                "unidad": "kg/ha",
                "pie": pie,
                "grafico": spec["grafico"],
                "x": list(ctx.ventana),
                "series": series,
                "eje": ctx.eje(todos, "kg/ha"),
                "eje2": None,
                "resumen": [
                    {"etiqueta": "Variación del rendimiento entre extremos",
                     "valor": texto_variacion(variacion_total(valores_depto))},
                    {"etiqueta": "Var. anual promedio",
                     "valor": texto_variacion(variacion_anual_promedio(valores_depto))},
                ],
                "nota": ("La línea punteada es el rendimiento de toda la provincia para el mismo "
                         "cultivo. Las campañas sin cosecha no se grafican: cortan la línea."),
            }
            vista["combos"]["|".join([geo, seleccion])] = {"elementos": [elemento]}
    return vista


# --------------------------------------------------------------------------
# Rankings
# --------------------------------------------------------------------------
def construir_ranking_cultivo(ctx, spec):
    """09-ranking-cultivo-produccion y 09-ranking-cultivo-rendimiento."""
    hechos = ctx.hechos
    medida = spec["variables"][0]
    cultivos = cultivos_visibles(ctx)
    vista = vista_base(ctx, spec, "ranking.html", [
        filtro_cultivo(ctx, cultivos, spec["defaults"]["cultivo"]),
        filtro_campania(ctx),
    ])
    pie = ctx.pie(spec)
    columnas = columnas_de(spec)
    for cultivo in cultivos:
        etiqueta = hechos.cultivo_para_titulo(cultivo)
        for campania in ctx.ventana:
            con_dato, sin_dato = [], []
            for geo in hechos.deptos:
                medidas = hechos.medidas(geo, campania, cultivo)
                valor, estado = valor_util(medidas, medida)
                if valor is None:
                    if estado != "sin_datos" or medidas:
                        sin_dato.append(hechos.nombre[geo])
                    continue
                con_dato.append((geo, hechos.nombre[geo], valor))
            faltan = [hechos.nombre[g] for g in hechos.deptos
                      if not hechos.medidas(g, campania, cultivo)]
            if not con_dato:
                continue
            ordenados = ordenar_desc(con_dato)
            puesto_de = puestos([(g, v) for g, _, v in ordenados])
            total_medidas = hechos.sde_prov.get((campania, cultivo)) or {}
            total_valor, _ = valor_util(total_medidas, medida)
            filas = []
            if total_valor is not None:
                filas.append({"total": True,
                              "celdas": fila_total(ctx, spec, hechos, total_valor, medida,
                                                   total_medidas, len(columnas))})
            for geo, nombre, valor in ordenados:
                filas.append({"id": geo,
                              "celdas": celdas_ranking(ctx, spec, hechos, geo, campania, cultivo,
                                                       medida, valor, puesto_de[geo], total_valor)})
            con_participacion = any(c["campo"] == "participacion_provincial_pct"
                                    for c in spec["columnas_tabla"])
            barras = [{"n": nombre,
                       "v": ctx.precision.valor(valor, medida, "departamento"),
                       "t": ctx.precision.texto(valor, medida, "departamento") + " " + UNIDAD[medida],
                       "extra": participacion_texto(valor, total_valor) + " de la provincia"
                                if con_participacion else ""}
                      for _, nombre, valor in ordenados]
            elemento = {
                "clase": "grafico",
                "titulo": ctx.titulo(spec, {"cultivo": cultivo, "campania": campania,
                                            "cultivo_para_titulo": etiqueta}),
                "subtitulo": limpiar(spec["subtitulo"]),
                "unidad": UNIDAD[medida],
                "pie": pie,
                "columnas": columnas,
                "filas": filas,
                "barras": barras,
                "color": ctx.colores.solido(medida),
                "eje": ctx.eje([b["v"] for b in barras], UNIDAD[medida]),
                "nota": nota_ranking(spec, nota_sin_dato(sorted(set(sin_dato + faltan)))),
            }
            vista["combos"]["|".join([cultivo, campania])] = {"elementos": [elemento]}
    return vista


def columnas_de(spec):
    columnas = []
    for columna in spec["columnas_tabla"]:
        etiqueta = columna["etiqueta"]
        columnas.append({"etiqueta": etiqueta,
                         "num": columna["campo"] not in ("departamento", "cultivo", "puesto")})
    return columnas


def fila_total(ctx, spec, hechos, total_valor, medida, medidas, ancho):
    celdas = ["", "Total provincia"]
    for columna in spec["columnas_tabla"][2:]:
        campo = columna["campo"]
        if campo == medida:
            celdas.append(ctx.precision.texto(total_valor, medida, "provincia"))
        elif campo == "participacion_provincial_pct":
            celdas.append("100,0%")
        elif campo in MEDIDAS:
            valor, _ = valor_util(medidas, campo)
            celdas.append(ctx.precision.texto(valor, campo, "provincia"))
        else:
            celdas.append("")
    return celdas[:ancho]


def celdas_ranking(ctx, spec, hechos, geo, campania, cultivo, medida, valor, puesto, total):
    medidas = hechos.medidas(geo, campania, cultivo) or {}
    celdas = ["%d°" % puesto, hechos.nombre[geo]]
    for columna in spec["columnas_tabla"][2:]:
        campo = columna["campo"]
        if campo == medida:
            celdas.append(ctx.precision.texto(valor, medida, "departamento"))
        elif campo == "participacion_provincial_pct":
            celdas.append(participacion_texto(valor, total))
        elif campo in MEDIDAS:
            otro, _ = valor_util(medidas, campo)
            celdas.append(ctx.precision.texto(otro, campo, "departamento"))
        else:
            celdas.append("")
    return celdas


def nota_ranking(spec, nota_faltantes):
    partes = []
    aviso = (spec.get("protocolo_tablas") or {}).get("advertencia")
    if aviso:
        partes.append(limpiar(aviso))
    if nota_faltantes:
        partes.append(nota_faltantes)
    return " ".join(partes)


def construir_ranking_total(ctx, spec):
    """09-ranking-total-producido: suma de todos los cultivos de la campaña."""
    hechos = ctx.hechos
    # AGREGADO: suma TODOS los cultivos con datos, tengan chip o no (universo_visible).
    cultivos = cultivos_con_datos(ctx)
    vista = vista_base(ctx, spec, "ranking.html", [
        filtro_campania(ctx),
        filtro_estacion(ctx, spec["opciones_estacion"]),
    ])
    vista["advertencias"] = [limpiar(a["texto_en_pantalla"]) for a in spec["advertencias"]]
    pie = ctx.pie(spec)
    for campania in ctx.ventana:
        for estacion in spec["opciones_estacion"]:
            lista = [c for c in cultivos
                     if estacion == "todos" or hechos.estacion.get(c) == estacion]
            con_dato, total_provincia = [], 0.0
            for geo in hechos.deptos:
                suma, informados = 0.0, 0
                for cultivo in lista:
                    valor, _ = valor_util(hechos.medidas(geo, campania, cultivo), "produccion_tn")
                    if valor is not None:
                        suma += valor
                        informados += 1
                if informados:
                    con_dato.append((geo, hechos.nombre[geo], suma, informados))
                    total_provincia += suma
            if not con_dato:
                continue
            ordenados = sorted(con_dato, key=lambda t: (-t[2], pr.clave_alfabetica(t[1])))
            puesto_de = puestos([(g, v) for g, _, v, _ in ordenados])
            filas = [{"total": True,
                      "celdas": ["", "Total provincia",
                                 ctx.precision.texto(total_provincia, "produccion_tn", "provincia"),
                                 str(len(lista)), "100,0%"]}]
            for geo, nombre, suma, informados in ordenados:
                filas.append({"id": geo, "celdas": [
                    "%d°" % puesto_de[geo], nombre,
                    ctx.precision.texto(suma, "produccion_tn", "departamento"),
                    str(informados), participacion_texto(suma, total_provincia)]})
            barras = [{"n": nombre,
                       "v": ctx.precision.valor(suma, "produccion_tn", "departamento"),
                       "t": ctx.precision.texto(suma, "produccion_tn", "departamento") + " tn",
                       "extra": participacion_texto(suma, total_provincia) + " de la provincia"}
                      for _, nombre, suma, _ in ordenados]
            sin_dato = [hechos.nombre[g] for g in hechos.deptos
                        if g not in {t[0] for t in con_dato}]
            elemento = {
                "clase": "grafico",
                "titulo": ctx.titulo(spec, {"campania": campania, "estacion": estacion}),
                "subtitulo": limpiar(spec["subtitulo"]),
                "unidad": "tn",
                "pie": pie,
                "columnas": columnas_de(spec),
                "filas": filas,
                "barras": barras,
                "color": ctx.colores.solido("produccion_tn"),
                "eje": ctx.eje([b["v"] for b in barras], "tn"),
                "nota": nota_sin_dato(sin_dato),
            }
            vista["combos"]["|".join([campania, estacion])] = {"elementos": [elemento]}
    return vista


def construir_ranking_promedio3(ctx, spec):
    """09-ranking-rendimiento-promedio-3: promedio simple de las ultimas 3 campañas."""
    hechos = ctx.hechos
    campanias = spec["ventana_propia"]["resueltas_2026_07_30"]
    cultivos = cultivos_visibles(ctx)
    vista = vista_base(ctx, spec, "ranking.html", [
        filtro_cultivo(ctx, cultivos, spec["defaults"]["cultivo"]),
    ])
    pie = ctx.pie(spec)
    columnas = ([{"etiqueta": "Departamento", "num": False}]
                + [{"etiqueta": c, "num": True} for c in campanias]
                + [{"etiqueta": "Promedio 3 campañas", "num": True},
                   {"etiqueta": "Ranking", "num": False}])
    for cultivo in cultivos:
        etiqueta = hechos.cultivo_para_titulo(cultivo)
        completos, parciales = [], []
        for geo in hechos.deptos:
            valores = [valor_util(hechos.medidas(geo, c, cultivo), "rendimiento_kg_ha")[0]
                       for c in campanias]
            presentes = [v for v in valores if v is not None]
            if len(presentes) == len(campanias):
                completos.append((geo, hechos.nombre[geo], sum(presentes) / len(presentes), valores))
            elif presentes:
                parciales.append((hechos.nombre[geo], len(presentes)))
        if not completos:
            continue
        ordenados = sorted(completos, key=lambda t: (-t[2], pr.clave_alfabetica(t[1])))
        puesto_de = puestos([(g, v) for g, _, v, _ in ordenados])
        filas = []
        for geo, nombre, promedio, valores in ordenados:
            celdas = [nombre]
            celdas += [ctx.precision.texto(v, "rendimiento_kg_ha", "departamento") for v in valores]
            celdas.append(ctx.precision.texto(promedio, "rendimiento_kg_ha", "departamento"))
            celdas.append("%d°" % puesto_de[geo])
            filas.append({"id": geo, "celdas": celdas})
        barras = [{"n": nombre,
                   "v": ctx.precision.valor(promedio, "rendimiento_kg_ha", "departamento"),
                   "t": ctx.precision.texto(promedio, "rendimiento_kg_ha", "departamento") + " kg/ha",
                   "extra": ""}
                  for _, nombre, promedio, _ in ordenados]
        nota = ("El promedio es simple, no ponderado por superficie cosechada, tal como lo calcula "
                "Juan Carlos Antuña. Los cálculos usan el valor sin redondear.")
        if parciales:
            nota += (" Fuera del ranking por no tener rendimiento en las 3 campañas: %s."
                     % pr.unir_lista(["%s (%d de 3)" % (n, c) for n, c in
                                      sorted(parciales, key=lambda t: pr.clave_alfabetica(t[0]))],
                                     {"separador_lista": ", ", "ultimo_de_lista": " y "}))
        elemento = {
            "clase": "grafico",
            "titulo": ctx.titulo(spec, {"cultivo": cultivo, "cultivo_para_titulo": etiqueta},
                                 campanias),
            "subtitulo": limpiar(spec["subtitulo"]),
            "unidad": "kg/ha",
            "pie": pie,
            "columnas": columnas,
            "filas": filas,
            "barras": barras,
            "color": ctx.colores.solido("rendimiento_kg_ha"),
            "eje": ctx.eje([b["v"] for b in barras], "kg/ha"),
            "nota": nota,
        }
        vista["combos"][cultivo] = {"elementos": [elemento]}
    ctx.ventanas["ventana_propia"] = list(campanias)
    return vista


# --------------------------------------------------------------------------
# Tortas
# --------------------------------------------------------------------------
def construir_cartera_departamento(ctx, spec):
    """09-departamento-cartera: dos tortas, verano e invierno, cada una suma 100% aparte."""
    hechos = ctx.hechos
    variables = spec["variables"]
    vista = vista_base(ctx, spec, "torta.html", [
        filtro_departamento(ctx),
        filtro_campania(ctx),
        filtro_variable(ctx, variables),
    ])
    pie = ctx.pie(spec)
    # Total y porcentajes sobre TODOS los cultivos con datos (agregado); como porcion con
    # nombre propio solo se dibujan los del catalogo de JC (universo_visible). Un cultivo
    # fuera del catalogo suma al total sin aparecer, y los porcentajes de los demas no cambian.
    cultivos = cultivos_con_datos(ctx)
    visibles = set(cultivos_visibles(ctx))
    for geo in hechos.deptos:
        for campania in ctx.ventana:
            for variable in variables:
                elementos = []
                for estacion in ["verano", "invierno"]:
                    lista = [c for c in cultivos if hechos.estacion.get(c) == estacion]
                    partes = []
                    for cultivo in lista:
                        valor, _ = valor_util(hechos.medidas(geo, campania, cultivo), variable)
                        if valor:
                            partes.append((cultivo, valor))
                    total = sum(v for _, v in partes)
                    partes = sorted(partes, key=lambda t: (-t[1], pr.clave_alfabetica(t[0])))
                    dibujadas = [(c, v) for c, v in partes if c in visibles]
                    elementos.append({
                        "clase": "grafico",
                        "titulo": ctx.titulo(spec, {"departamento": geo, "campania": campania,
                                                    "variable": variable, "estacion": estacion}),
                        "subtitulo": limpiar(spec["subtitulo"]),
                        "unidad": "%",
                        "pie": pie,
                        "vacio": not dibujadas,
                        "leyenda_vacia": "Sin cultivos de %s en esta campaña" % estacion,
                        "porciones": [
                            {"n": cultivo, "v": valor,
                             "t": ctx.precision.texto(valor, variable, "departamento") + " " + UNIDAD[variable],
                             "pct": pr.fmt_pct(valor / total * 100, 1),
                             "color": ctx.color_cultivo[cultivo]}
                            for cultivo, valor in dibujadas],
                        "total": ("Total de %s: %s %s" % (
                            ESTACIONES[estacion].lower(),
                            ctx.precision.texto(total, variable, "departamento"),
                            UNIDAD[variable])) if dibujadas else "",
                        "nota": nota_provisorios(ctx, [c for c, _ in dibujadas]),
                    })
                pr.numerar(ctx.protocolo, elementos)
                for elemento in elementos:
                    if elemento["rotulo"]:
                        elemento["titulo"] = (elemento["rotulo"]
                                              + ctx.protocolo["tipografia"]["separador_titulo"]
                                              + elemento["titulo"])
                if all(e["vacio"] for e in elementos):
                    continue
                vista["combos"]["|".join([geo, campania, variable])] = {"elementos": elementos}
    return vista


def construir_torta_noa(ctx, spec):
    """09-noa-participacion-provincia: RESERVADA. Compara provincias entre si."""
    hechos = ctx.hechos
    campania = spec["defaults"]["campania"]
    provincias = sorted({clave[0] for clave in hechos.comp_depto} | {"sde"})
    nombres = {"sde": "Santiago del Estero", "salta": "Salta", "tucuman": "Tucumán",
               "catamarca": "Catamarca", "jujuy": "Jujuy"}
    # Mismo universo visible que el resto del sitio: el cultivo es una opcion elegible, asi
    # que ademas de datos en la comparacion tiene que estar en el catalogo de JC.
    cultivos = sorted({clave[-1] for clave in hechos.comp_depto
                       if clave[-2] == campania and hechos.rol.get(clave[-1]) in ("agregado", "simple")
                       and ctx.iconos_cultivo.get(clave[-1])},
                      key=pr.clave_alfabetica)
    vista = vista_base(ctx, spec, "torta.html", [
        filtro_cultivo(ctx, cultivos, spec["defaults"]["cultivo"]),
        {"id": "campania", "etiqueta": "Campaña", "opciones": opciones([campania]),
         "defecto": campania},
    ])
    vista["advertencias"] = [limpiar(a["texto_en_pantalla"]) for a in spec["advertencias"]]
    pie = ctx.pie(spec)
    # El primario queda reservado para Santiago del Estero (protocolo, comparaciones_geograficas).
    colores = ctx.colores.por_categoria([p for p in provincias if p != "sde"],
                                        excluir=(ctx.theme["colores"]["primario"],))
    for cultivo in cultivos:
        partes = []
        for provincia in provincias:
            suma = 0.0
            for clave, medidas in hechos.comp_depto.items():
                if clave[0] == provincia and clave[2] == campania and clave[3] == cultivo:
                    valor, _ = valor_util(medidas, "produccion_tn")
                    suma += valor or 0.0
            if provincia == "sde":
                suma = 0.0
                for geo in hechos.deptos:
                    valor, _ = valor_util(hechos.medidas(geo, campania, cultivo), "produccion_tn")
                    suma += valor or 0.0
            if suma:
                partes.append((provincia, suma))
        if not partes:
            continue
        total = sum(v for _, v in partes)
        partes = sorted(partes, key=lambda t: (-t[1], nombres.get(t[0], t[0])))
        elemento = {
            "clase": "grafico",
            "titulo": ctx.titulo(spec, {"cultivo": cultivo, "campania": campania,
                                        "cultivo_para_titulo": hechos.cultivo_para_titulo(cultivo)}),
            "subtitulo": limpiar(spec["subtitulo"]),
            "unidad": "%",
            "pie": pie,
            "vacio": False,
            "leyenda_vacia": "",
            "porciones": [
                {"n": nombres.get(p, p), "v": v,
                 "t": pr.fmt_numero(v) + " tn",
                 "pct": pr.fmt_pct(v / total * 100, 1),
                 "color": ctx.theme["colores"]["primario"] if p == "sde" else colores[p]}
                for p, v in partes],
            "total": "Total del NOA: %s tn" % pr.fmt_numero(total),
            "nota": ("Los totales por provincia se arman sumando los departamentos que informaron "
                     "el cultivo: la fuente no trae fila de total provincial para el NOA."),
        }
        vista["combos"]["|".join([cultivo, campania])] = {"elementos": [elemento]}
    return vista


# --------------------------------------------------------------------------
# Lista y tabla
# --------------------------------------------------------------------------
def construir_ficha_departamento(ctx, spec):
    """09-departamento-ficha-cultivos: la tabla que se abre al hacer clic en el mapa."""
    hechos = ctx.hechos
    cultivos = cultivos_visibles(ctx)
    vista = vista_base(ctx, spec, "lista.html", [
        filtro_departamento(ctx),
        filtro_campania(ctx),
    ])
    pie = ctx.pie(spec)
    columnas = [{"etiqueta": c["etiqueta"],
                 "num": c["campo"] not in ("cultivo", "estacion")}
                for c in spec["columnas"]]
    for geo in hechos.deptos:
        for campania in ctx.ventana:
            filas = []
            candidatos = []
            for cultivo in cultivos:
                medidas = hechos.medidas(geo, campania, cultivo)
                if not medidas:
                    continue
                produccion, _ = valor_util(medidas, "produccion_tn")
                candidatos.append((cultivo, medidas, produccion or 0.0))
            if not candidatos:
                continue
            for cultivo, medidas, _ in sorted(candidatos,
                                              key=lambda t: (-t[2], pr.clave_alfabetica(t[0]))):
                celdas = [cultivo, ESTACIONES[hechos.estacion.get(cultivo, "verano")].split()[-1].capitalize()]
                for medida in MEDIDAS:
                    valor, estado = valor_util(medidas, medida)
                    if valor is None:
                        celdas.append({"t": DISPLAY_ESTADO[estado] or "S/D", "c": "sd"})
                    else:
                        celdas.append(ctx.precision.texto(valor, medida, "departamento"))
                provincial = hechos.sde_prov.get((campania, cultivo)) or {}
                total, _ = valor_util(provincial, "produccion_tn")
                propio, _ = valor_util(medidas, "produccion_tn")
                celdas.append(participacion_texto(propio, total))
                filas.append({"celdas": celdas})
            elemento = {
                "clase": "tabla",
                "titulo": ctx.titulo(spec, {"departamento": geo, "campania": campania}),
                "subtitulo": limpiar(spec["subtitulo"]),
                "pie": pie,
                "columnas": columnas,
                "filas": filas,
                "nota": ("La participación se calcula sobre la producción de la fila 'Total "
                         "provincia' del mismo cultivo y campaña. Es participación dentro de la "
                         "provincia, no comparación entre provincias."),
            }
            vista["combos"]["|".join([geo, campania])] = {"elementos": [elemento]}
    vista["enlaces"] = [
        {"texto": "Cartera de cultivos", "href": "09-departamento-cartera.html"},
        {"texto": "Evolución de rendimientos", "href": "09-departamento-evolucion-rendimientos.html"},
        {"texto": "Posición en el ranking", "href": "09-departamento-posicion-ranking.html"},
    ]
    return vista


def construir_datos_departamento(ctx, spec):
    """09-departamento-datos: la puerta del area territorial (boton 'Datos por Departamento').

    Habilitada el 10-ago-2026 (segunda tanda, Facu con JC presente). Se elige un departamento
    y un cultivo del catalogo de JC y se ven: los KPIs de la ultima campaña (secuencia fija,
    campaña escrita en el rotulo: parametros_explicitos), la evolucion de cosecha y produccion
    (el grafico del mockup, a grano departamento) y la tabla por campaña. Dos cuadros, cada
    uno con su titulo de protocolo: el de la tabla se compone con
    `tabla_por_campania.titulo_componentes` y la plantilla del tipo `lista`, igual que
    mapa.html compone el de su ranking vinculado con la plantilla `ranking`.
    """
    hechos = ctx.hechos
    cultivos = cultivos_visibles(ctx)
    vista = vista_base(ctx, spec, "serie.html", [
        filtro_departamento(ctx),
        filtro_cultivo(ctx, cultivos, spec["defaults"]["cultivo"]),
    ], notas_extra=("estimacion-departamental",))
    vista["particion"] = "departamento"
    # Esta pagina ES el departamento elegido (la hoja "Agri 1 Dto" de la maqueta: la miga dice
    # "Dto ALBERDI" y el selector dice "Seleccione otro departamento si desea visualizar"). El
    # cultivo se acomoda si no tiene datos ahi; el departamento no se toca.
    vista["filtro_sujeto"] = "departamento"
    # El motivo que lleva un chip apagado. Es EL caso que puso JC en su maqueta ("si no hay
    # datos para garbanzo en departamento Alberdi, QUE NO PUEDA PONERSE ACTIVO"), asi que la
    # pagina lo dice con esas palabras en vez del texto generico.
    vista["sin_opcion"] = "Sin datos de {opcion} en este departamento."
    vista["enlaces"] = [{"texto": destino["accion"], "href": destino["va_a"] + ".html"}
                        for destino in spec["navegacion"]]
    pie = ctx.pie(spec)
    ultima = ctx.campania_defecto
    spec_tabla = dict(spec, titulo_componentes=spec["tabla_por_campania"]["titulo_componentes"])
    columnas = [{"etiqueta": c["etiqueta"], "num": c["campo"] != "campania"}
                for c in spec["tabla_por_campania"]["columnas"]]
    medidas_tabla = [c["campo"] for c in spec["tabla_por_campania"]["columnas"]
                     if c["campo"] != "campania"]
    for geo in hechos.deptos:
        for cultivo in cultivos:
            cosechada, _ = serie_por_campania(ctx, geo, cultivo, "sup_cosechada_ha", ctx.ventana)
            produccion, _ = serie_por_campania(ctx, geo, cultivo, "produccion_tn", ctx.ventana)
            if all(v is None for v in cosechada) and all(v is None for v in produccion):
                continue
            valores_filtro = {"departamento": geo, "cultivo": cultivo,
                              "cultivo_para_titulo": hechos.cultivo_para_titulo(cultivo)}
            # KPIs de la ultima campaña: secuencia fija de JC, con la campaña en el rotulo.
            medidas_kpi = hechos.medidas(geo, ultima, cultivo)
            resumen = []
            for medida in spec["indicadores"]["medidas"]:
                valor, _ = valor_util(medidas_kpi, medida)
                resumen.append({
                    "etiqueta": "%s · campaña %s" % (ETIQUETA_VARIABLE[medida], ultima),
                    "valor": (ctx.precision.texto(valor, medida, "departamento")
                              + " " + UNIDAD[medida]) if valor is not None else "S/D",
                })
            eje_izq = ctx.eje(cosechada, "ha")
            eje_der = ctx.eje_secundario(produccion, "tn", len(eje_izq["etiquetas"]) - 1)
            elemento_grafico = {
                "clase": "grafico",
                # Titulo LITERAL de la hoja "Agri 1 Dto" de la maqueta (spec.titulo_protocolo;
                # revision del 30-sep-2026, "los titulos de la maqueta son literales"). Misma
                # plantilla que el grafico del tablero, con "Departamento X" donde el
                # provincial dice "Total".
                "titulo": titulo_literal(spec["titulo_protocolo"],
                                         Cultivo=valores_filtro["cultivo_para_titulo"],
                                         Departamento=hechos.nombre[geo],
                                         desde=ctx.ventana[0], hasta=ctx.ventana[-1]),
                "subtitulo": "Superficie cosechada en hectáreas y producción en toneladas, por campaña",
                "unidad": ["ha", "tn"],
                "pie": pie,
                "grafico": spec["grafico"],
                "x": list(ctx.ventana),
                "series": [
                    {"nombre": "Superficie cosechada", "tipo": "line", "eje": 0,
                     "apilado": False, "color": ctx.colores.solido("sup_cosechada_ha"),
                     "v": cosechada,
                     "t": [ctx.precision.texto(v, "sup_cosechada_ha", "departamento") + " ha"
                           for v in cosechada],
                     "extra": [""] * len(cosechada)},
                    {"nombre": "Producción", "tipo": "line", "eje": 1, "apilado": False,
                     "color": ctx.colores.solido("produccion_tn"), "v": produccion,
                     "t": [ctx.precision.texto(v, "produccion_tn", "departamento") + " tn"
                           for v in produccion],
                     "extra": [""] * len(produccion)},
                ],
                "eje": eje_izq,
                "eje2": eje_der,
                "resumen": resumen,
                "nota": "Las campañas sin cosecha no se grafican: cortan la línea.",
            }
            filas = []
            for campania in ctx.ventana:
                medidas = hechos.medidas(geo, campania, cultivo)
                celdas = [campania]
                for medida in medidas_tabla:
                    valor, estado = valor_util(medidas, medida)
                    if valor is None:
                        celdas.append({"t": DISPLAY_ESTADO[estado] or "S/D", "c": "sd"})
                    else:
                        celdas.append(ctx.precision.texto(valor, medida, "departamento"))
                filas.append({"celdas": celdas})
            elemento_tabla = {
                "clase": "tabla",
                "titulo": titulo_literal(spec["tabla_por_campania"]["titulo_protocolo"],
                                         Cultivo=valores_filtro["cultivo_para_titulo"],
                                         Departamento=hechos.nombre[geo],
                                         desde=ctx.ventana[0], hasta=ctx.ventana[-1]),
                "subtitulo": limpiar(spec["subtitulo"]),
                "pie": pie,
                "columnas": columnas,
                "filas": filas,
                "nota": ("Cada estado se muestra tal cual ('Sembrado sin cosechar', 'Sin "
                         "datos'): un departamento sin dato no es un departamento con cero."),
            }
            vista["combos"]["|".join([geo, cultivo])] = {
                "elementos": [elemento_grafico, elemento_tabla]}
    return vista


def construir_posicion_ranking(ctx, spec):
    """09-departamento-posicion-ranking: cultivo por fila, campaña por columna, puesto en la celda."""
    hechos = ctx.hechos
    variables = ["produccion_tn", "rendimiento_kg_ha"]
    cultivos = cultivos_visibles(ctx)
    vista = vista_base(ctx, spec, "tabla-variaciones.html", [
        filtro_departamento(ctx),
        filtro_variable(ctx, variables),
    ])
    pie = ctx.pie(spec)
    campanias = list(reversed(ctx.ventana))
    columnas = [{"etiqueta": "Cultivo", "num": False}] + [{"etiqueta": c, "num": True}
                                                          for c in campanias]
    tabla_puestos = {}
    for variable in variables:
        for cultivo in cultivos:
            for campania in ctx.ventana:
                con_dato = []
                for geo in hechos.deptos:
                    valor, _ = valor_util(hechos.medidas(geo, campania, cultivo), variable)
                    if valor is not None:
                        con_dato.append((geo, hechos.nombre[geo], valor))
                ordenados = ordenar_desc(con_dato)
                tabla_puestos[(variable, cultivo, campania)] = puestos(
                    [(g, v) for g, _, v in ordenados])

    for geo in hechos.deptos:
        for variable in variables:
            filas = []
            for cultivo in cultivos:
                celdas, mejor, alguno = [cultivo], None, False
                for campania in campanias:
                    puesto = tabla_puestos[(variable, cultivo, campania)].get(geo)
                    if puesto is None:
                        celdas.append({"t": "S/D", "c": "sd"})
                    else:
                        alguno = True
                        celdas.append({"t": "%d°" % puesto, "c": ""})
                        mejor = puesto if mejor is None else min(mejor, puesto)
                if not alguno:
                    continue
                for celda in celdas[1:]:
                    if isinstance(celda, dict) and celda["t"] == "%d°" % mejor:
                        celda["c"] = "destacada"
                filas.append({"celdas": celdas, "_mejor": mejor})
            if not filas:
                continue
            filas = sorted(filas, key=lambda f: (f["_mejor"], pr.clave_alfabetica(f["celdas"][0])))
            for fila in filas:
                fila.pop("_mejor")
            elemento = {
                "clase": "tabla",
                "titulo": ctx.titulo(spec, {"departamento": geo, "variable": variable}, ctx.ventana),
                "subtitulo": limpiar(spec["subtitulo"]),
                "pie": pie,
                "columnas": columnas,
                "filas": filas,
                "nota": ("El puesto se calcula entre los departamentos que informaron ese cultivo "
                         "en esa campaña. Los empates comparten puesto y el siguiente salta. "
                         "En negrita, el mejor puesto de cada cultivo. S/D = el departamento no "
                         "informó ese cultivo esa campaña."),
            }
            vista["combos"]["|".join([geo, variable])] = {"elementos": [elemento]}
    return vista


def construir_participacion_pais(ctx, spec):
    """09-pais-participacion-sde: RESERVADA. Santiago contra el total del pais."""
    hechos = ctx.hechos
    campania = spec["defaults"]["campania"]
    variables = ["sup_sembrada_ha", "produccion_tn"]
    excluidos = {e["cultivo"]: limpiar(e["leyenda_en_pantalla"])
                 for e in spec["exclusiones_visibles"]["cultivos"]}
    vista = vista_base(ctx, spec, "ranking.html", [
        {"id": "campania", "etiqueta": "Campaña", "opciones": opciones([campania]),
         "defecto": campania},
        filtro_variable(ctx, variables),
    ])
    pie = ctx.pie(spec)
    for variable in variables:
        filas_datos, sin_pais = [], []
        for (camp, cultivo), medidas in sorted(hechos.sde_prov.items()):
            if camp != campania:
                continue
            propio, _ = valor_util(medidas, variable)
            if propio is None:
                continue
            del_pais = hechos.pais.get((campania, cultivo))
            if not del_pais:
                sin_pais.append(cultivo)
                continue
            nacional, _ = valor_util(del_pais, variable)
            if not nacional:
                sin_pais.append(cultivo)
                continue
            filas_datos.append((cultivo, propio, nacional, propio / nacional * 100))
        if not filas_datos:
            continue
        filas_datos.sort(key=lambda t: (-t[3], pr.clave_alfabetica(t[0])))
        columnas = [{"etiqueta": "Cultivo", "num": False},
                    {"etiqueta": "Santiago del Estero (%s)" % UNIDAD[variable], "num": True},
                    {"etiqueta": "Total país (%s)" % UNIDAD[variable], "num": True},
                    {"etiqueta": "% del país", "num": True}]
        filas = [{"celdas": [cultivo, pr.fmt_numero(propio), pr.fmt_numero(nacional),
                             pr.fmt_pct(pct, 1)]}
                 for cultivo, propio, nacional, pct in filas_datos]
        # Los cultivos sin fila nacional NO se borran en silencio: van listados con la leyenda
        # en lugar del porcentaje (spec, `exclusiones_visibles`).
        for cultivo in sorted(set(sin_pais), key=pr.clave_alfabetica):
            leyenda = excluidos.get(cultivo, "La fuente no informa este cultivo en el total del país.")
            propio, _ = valor_util(hechos.sde_prov.get((campania, cultivo)) or {}, variable)
            filas.append({"celdas": [cultivo, pr.fmt_numero(propio), "—",
                                     {"t": leyenda, "c": "sd"}]})
        barras = [{"n": cultivo, "v": float(pr.redondear(pct, 1)), "t": pr.fmt_pct(pct, 1),
                   "extra": "%s de %s %s" % (pr.fmt_numero(propio), pr.fmt_numero(nacional),
                                             UNIDAD[variable])}
                  for cultivo, propio, nacional, pct in filas_datos]
        elemento = {
            "clase": "grafico",
            "titulo": ctx.titulo(spec, {"campania": campania, "variable": variable}),
            "subtitulo": limpiar(spec["subtitulo"]),
            "unidad": "%",
            "pie": pie,
            "columnas": columnas,
            "filas": filas,
            "barras": barras,
            "color": ctx.theme["colores"]["primario"],
            "eje": ctx._con_etiquetas(pr.marcas_eje(0, max(b["v"] for b in barras)), "%", 0, "%"),
            "nota": ("Cada cultivo se compara contra su equivalente exacto del país: nunca un "
                     "total contra una variedad. Si la fuente no trae la fila nacional de ese "
                     "cultivo, la fila queda sin porcentaje, con la aclaración al lado. "
                     "\"Poroto total\" no figura en este cuadro porque la fuente tampoco informa "
                     "un total provincial de poroto para Santiago del Estero: solo trae las "
                     "variedades por separado, y no armamos un total que la fuente no trajo."),
        }
        vista["combos"]["|".join([campania, variable])] = {"elementos": [elemento]}
    return vista


# ===========================================================================
# BASE 85 - MOVIMIENTOS DE HACIENDA (familia dte)
# ===========================================================================
# La base 9 y la 85 no comparten ni el hecho, ni el grano temporal, ni las medidas, ni la regla
# de redondeo, asi que tampoco comparten contexto. Lo que SI comparten, y por eso vive una sola
# vez arriba, es el protocolo de presentacion, el theme, la navegacion, la cascara de la vista
# y las verificaciones sobre la vista terminada.

MESES_CORTOS = ["Ene", "Feb", "Mar", "Abr", "May", "Jun",
                "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]

ETIQUETA_APERTURA = {"total": "Total", "categoria": "Por categoría",
                     "departamento": "Por departamento"}

# Mensaje del combo vacio en las vistas que cruzan medida con categoria. No es un error: es que
# la fuente no abre los documentos por categoria. Ver hacienda.CATEGORIA_DE_DOCUMENTOS.
SIN_CATEGORIA_EN_DOCUMENTOS = (
    "Los documentos de tránsito no se abren por categoría: un mismo DTE puede amparar animales "
    "de varias. Seleccione la categoría «Total» o cambie la medida a cabezas.")


class ContextoHacienda:
    """El mismo papel que `Contexto`, para la base 85. Misma interfaz publica."""

    def __init__(self, hechos):
        self.protocolo = pr.cargar_protocolo()
        self.comunes = pr.cargar_comunes(85)
        self.theme = pr.cargar_theme()
        self.navegacion = pr.cargar_yaml(os.path.join(DIR_SITE, "navegacion.yaml"))
        self.hechos = hechos
        self.colores = pr.Colores(self.protocolo, self.comunes, self.theme)
        self.notas = self.comunes["notas_metodologicas"]

        universos = self.comunes["universos"]
        self.universos = {k: v for k, v in universos.items() if isinstance(v, dict)}
        self.etiqueta_universo = {k: v["etiqueta"] for k, v in self.universos.items()}
        self.titulador = pr.Titulador(
            self.protocolo, self.comunes, 85,
            recortes={k: v["etiqueta_corta"] for k, v in self.universos.items()})

        ventana = self.comunes["ventana_anios"]
        self.anios = [a for a in ventana["resueltos_2026_07_31"] if a in hechos.anios]
        self.anio_en_curso = self.comunes["anio_en_curso"]["anio"]
        # La ventana "cerrada" es la que usan los totales, los rankings y las variaciones. El año
        # en curso llega hasta mayo: en una comparacion anual apareceria como un derrumbe que no
        # existe (_comunes-base-85.anio_en_curso).
        self.anios_cerrados = [a for a in self.anios if a != self.anio_en_curso]
        self.anio_defecto = ventana["anio_por_defecto"]

        self.categorias = list(self.comunes["agregados"]["componentes"])
        self.color_categoria = self.colores.por_categoria(self.categorias)

    # -- textos ---------------------------------------------------------
    def pie(self, spec):
        esperado = (spec.get("fuente") or {}).get("organismo_esperado")
        reales = sorted(self.hechos.fuentes)
        if esperado and reales != [esperado]:
            raise pr.ErrorDeProtocolo(
                "%s espera fuente %r y el mart trae %r" % (spec["slug_vista"], esperado, reales))
        return pr.pie_de_fuente(self.protocolo, reales,
                                (spec.get("fuente") or {}).get("publicacion"))

    def subtitulo_unidad(self, unidad, categoria=None):
        """La unidad, y la categoria cuando la vista tiene selector.

        El protocolo pide que el subtitulo lleve "la unidad de medida, y cualquier recorte del
        universo que cambie como se lee el numero". La categoria es exactamente eso: el mismo
        cuadro con "Vacas" y con "Total" muestra dos cosas distintas, y el titulo no la nombra.
        """
        texto = pr.subtitulo_por_unidad(self.protocolo, unidad)
        if categoria and categoria != "Total":
            return "%s - categoría: %s" % (texto, pr.minuscula_inicial(categoria))
        return texto

    def titulo(self, spec, valores, anios=None, tipo=None, grafico=None):
        return self.titulador.componer(
            spec, valores, self.hechos.nombre, campanias_efectivas=anios,
            ventanas={"ventana_anios": self.anios_cerrados}, tipo=tipo, grafico=grafico)

    def notas_de(self, spec, extra=()):
        ids = list(spec.get("notas_metodologicas") or []) + list(extra)
        vistas, salida = set(), []
        for nota_id in ids:
            if nota_id in vistas or nota_id not in self.notas:
                continue
            vistas.add(nota_id)
            nota = self.notas[nota_id]
            salida.append({"titulo": nota["titulo"], "texto": " ".join(nota["texto"].split())})
        return salida

    # -- numeros ---------------------------------------------------------
    def texto(self, valor):
        """Cabezas y documentos son conteos exactos: se muestran completos, sin redondear
        (_comunes-base-85.precision_display). No hay `Precision` como en la base 9 porque no
        hay nada que redondear: el dato no es una estimacion."""
        return pr.fmt_numero(valor, 0)

    def eje(self, valores, unidad):
        limpios = [v for v in valores if v is not None]
        marcas = pr.marcas_eje(min(limpios + [0.0]), max(limpios + [0.0]))
        etiquetas = {clave_js(m): pr.fmt_numero(m, 0) for m in marcas["marcas"]}
        return {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
                "etiquetas": etiquetas, "nombre": hac.NOMBRE_EJE[unidad],
                "minimo": minimo_rotuladas()}

    def eje_secundario(self, valores, unidad, intervalos):
        """Eje derecho con la MISMA cantidad de intervalos que el izquierdo: asi las marcas de
        los dos caen sobre las mismas lineas de grilla. Lo usa el cruce de medidas del zoom,
        donde cabezas y documentos comparten cuadro y no pueden compartir escala."""
        limpios = [v for v in valores if v is not None]
        marcas = pr.marcas_eje_secundario(min(limpios + [0.0]), max(limpios + [0.0]), intervalos)
        etiquetas = {clave_js(m): pr.fmt_numero(m, 0) for m in marcas["marcas"]}
        return {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
                "etiquetas": etiquetas, "nombre": hac.NOMBRE_EJE[unidad],
                "minimo": minimo_rotuladas()}

    def eje_porcentual(self):
        marcas = pr.marcas_eje(0, 100)
        etiquetas = {clave_js(m): pr.fmt_numero(m, 0) + "%" for m in marcas["marcas"]}
        return {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
                "etiquetas": etiquetas, "nombre": NOMBRE_EJE["%"],
                "minimo": minimo_rotuladas()}


# --------------------------------------------------------------------------
# Filtros de la base 85
# --------------------------------------------------------------------------
def h_filtro_anio(ctx):
    """Igual que filtro_campania: el año es el periodo y va en la barra verde, en chips."""
    return {"id": "anio", "etiqueta": "Año", "zona": "periodo",
            "opciones": [{"v": str(a), "t": str(a), "corto": str(a)[2:]}
                         for a in ctx.anios_cerrados],
            "defecto": str(ctx.anio_defecto)}


def h_filtro_medida(ctx, spec):
    return {"id": "medida", "etiqueta": "Medida",
            "opciones": opciones(spec["opciones_medida"], hac.ETIQUETA_MEDIDA),
            "defecto": spec["defaults"]["medida"]}


def h_filtro_categoria(ctx, spec):
    return {"id": "categoria", "etiqueta": "Categoría",
            "opciones": opciones(spec["opciones_categoria"]),
            "defecto": spec["defaults"]["categoria"]}


def h_filtro_recorte(ctx, spec):
    return {"id": "recorte", "etiqueta": "Movimientos",
            "opciones": opciones(spec["opciones_recorte"], ctx.etiqueta_universo),
            "defecto": spec["defaults"]["recorte"]}


def h_filtro_apertura(ctx, spec, campo="apertura", etiqueta="Apertura"):
    return {"id": campo, "etiqueta": etiqueta,
            "opciones": opciones(spec["opciones_%s" % campo], ETIQUETA_APERTURA),
            "defecto": spec["defaults"][campo]}


def h_filtro_departamento(ctx, deptos, defecto):
    etiquetas = {geo: ctx.hechos.nombre[geo] for geo in deptos}
    return {"id": "departamento", "etiqueta": "Departamento",
            "opciones": opciones(deptos, etiquetas), "defecto": defecto}


def h_recorte_de(spec):
    return spec["universo"]["recorte"]


def h_categorias_visibles(ctx, medida):
    """Con medida = documentos no hay apertura por categoria: la fuente no la informa."""
    return [] if medida == "documentos" else ctx.categorias


def h_variaciones(ctx, valores):
    return [{"etiqueta": "Variación del período",
             "valor": texto_variacion(variacion_total(valores))},
            {"etiqueta": "Var. anual promedio",
             "valor": texto_variacion(variacion_anual_promedio(valores))}]


def h_textos_y_variacion(ctx, valores, unidad_texto):
    """Etiquetas del tooltip: el valor, y entre parentesis la variacion contra el año anterior."""
    textos, extras, anterior = [], [], None
    for valor in valores:
        textos.append(ctx.texto(valor) + " " + unidad_texto)
        if valor is not None and anterior:
            extras.append(texto_variacion(valor / anterior - 1))
        else:
            extras.append("")
        if valor is not None:
            anterior = valor
    return textos, extras


def h_unidad_texto(medida):
    return "cabezas" if hac.UNIDAD[medida] == "cabezas" else "DTE"


# --------------------------------------------------------------------------
# 85-evolucion-movimientos (+ internos, extraccion, introduccion)
# --------------------------------------------------------------------------
def construir_hacienda_evolucion(ctx, spec):
    """Los cuatro cuadros anuales de JC (Modelo Analisis f2, f10, f18, f27).

    Un solo constructor para las cuatro vistas: lo unico que cambia entre ellas es el universo,
    que sale del spec. Es la misma economia que hace JC en su planilla, donde los cuatro cuadros
    tienen exactamente la misma forma.
    """
    hechos = ctx.hechos
    recorte = h_recorte_de(spec)
    vista = vista_base(ctx, spec, "serie.html", [
        h_filtro_medida(ctx, spec),
        h_filtro_apertura(ctx, spec),
    ])
    vista["sin_combinacion"] = SIN_CATEGORIA_EN_DOCUMENTOS
    pie = ctx.pie(spec)
    anios = ctx.anios_cerrados

    for medida in spec["opciones_medida"]:
        unidad = hac.UNIDAD[medida]
        for apertura in spec["opciones_apertura"]:
            valores_filtro = {"medida": medida, "apertura": apertura}
            totales = [hechos.total_anual(recorte, a, "Total", medida) for a in anios]
            if all(v is None for v in totales):
                continue
            if apertura == "total":
                textos, extras = h_textos_y_variacion(ctx, totales, h_unidad_texto(medida))
                series = [{"nombre": hac.ETIQUETA_MEDIDA[medida], "tipo": "bar", "eje": 0,
                           "apilado": False, "color": ctx.colores.solido(medida),
                           "v": totales, "t": textos, "extra": extras}]
                resumen = h_variaciones(ctx, totales)
            else:
                categorias = h_categorias_visibles(ctx, medida)
                if not categorias:
                    continue
                series = []
                for categoria in categorias:
                    valores = [hechos.total_anual(recorte, a, categoria, medida) for a in anios]
                    if all(not v for v in valores):
                        continue
                    series.append({
                        "nombre": categoria, "tipo": "bar", "eje": 0, "apilado": True,
                        "color": ctx.color_categoria[categoria], "v": valores,
                        "t": [ctx.texto(v) + " " + h_unidad_texto(medida) for v in valores],
                        "extra": [participacion_texto(v, totales[i]) + " del total"
                                  for i, v in enumerate(valores)]})
                resumen = []
            # El eje se calcula sobre el TOTAL en los dos casos: con apertura por categoria las
            # barras estan apiladas, asi que la altura de la pila es el total, no el maximo de
            # una serie.
            elemento = {
                "clase": "grafico",
                "titulo": ctx.titulo(spec, valores_filtro, anios),
                "subtitulo": ctx.subtitulo_unidad(unidad),
                "unidad": unidad,
                "pie": pie,
                "grafico": "barras-apiladas" if apertura == "categoria" else "barras",
                "x": [str(a) for a in anios],
                "series": series,
                "eje": ctx.eje(totales, unidad),
                "eje2": None,
                "resumen": resumen,
                "nota": nota_total_vs_categorias(ctx, apertura),
            }
            vista["combos"]["|".join([medida, apertura])] = {"elementos": [elemento]}
    return vista


def nota_total_vs_categorias(ctx, apertura):
    if apertura != "categoria":
        return ""
    return ("Las barras suman las ocho categorías que informa la fuente. El total de cada año "
            "puede quedar apenas por encima: hay movimientos donde el documento no clasifica "
            "todos los animales.")


# --------------------------------------------------------------------------
# 85-participacion-categorias
# --------------------------------------------------------------------------
def construir_hacienda_participacion(ctx, spec):
    """JC f2 y f17: 'Participación por categoría sobre total', con selector de universo."""
    hechos = ctx.hechos
    vista = vista_base(ctx, spec, "serie.html", [h_filtro_recorte(ctx, spec)])
    pie = ctx.pie(spec)
    anios = ctx.anios_cerrados

    for recorte in spec["opciones_recorte"]:
        totales = [hechos.total_anual(recorte, a, "Total", "cabezas") for a in anios]
        if all(not v for v in totales):
            continue
        series = []
        for categoria in ctx.categorias:
            crudos = [hechos.total_anual(recorte, a, categoria, "cabezas") for a in anios]
            if all(not v for v in crudos):
                continue
            porcentajes = [None if not totales[i] or v is None else v / totales[i] * 100
                           for i, v in enumerate(crudos)]
            series.append({
                "nombre": categoria, "tipo": "bar", "eje": 0, "apilado": True,
                "color": ctx.color_categoria[categoria], "v": porcentajes,
                "t": [pr.fmt_pct(p, 1) if p is not None else "S/D" for p in porcentajes],
                "extra": [ctx.texto(v) + " cabezas" if v is not None else "" for v in crudos]})
        elemento = {
            "clase": "grafico",
            "titulo": ctx.titulo(spec, {"recorte": recorte}, anios),
            "subtitulo": limpiar(spec["subtitulo"]),
            "unidad": "%",
            "pie": pie,
            "grafico": spec["grafico"],
            "x": [str(a) for a in anios],
            "series": series,
            "eje": ctx.eje_porcentual(),
            "eje2": None,
            "resumen": [],
            "nota": ("El denominador es el total que informa la fuente, no la suma de las ocho "
                     "categorías. Por eso la barra puede no llegar exactamente al 100%."),
        }
        vista["combos"][recorte] = {"elementos": [elemento]}
    return vista


# --------------------------------------------------------------------------
# 85-ranking-departamento-origen
# --------------------------------------------------------------------------
def construir_hacienda_ranking_depto(ctx, spec):
    """JC f48-f79: el ranking de los 27 departamentos por hacienda movida."""
    hechos = ctx.hechos
    recorte = h_recorte_de(spec)
    deptos = hechos.deptos_con_movimiento(recorte)
    vista = vista_base(ctx, spec, "ranking.html", [
        h_filtro_anio(ctx), h_filtro_medida(ctx, spec), h_filtro_categoria(ctx, spec),
    ])
    vista["sin_combinacion"] = SIN_CATEGORIA_EN_DOCUMENTOS
    vista["enlaces"] = [
        {"texto": "Ver el mapa", "href": "85-mapa-movimientos-departamento.html"},
        {"texto": "Evolución de un departamento", "href": "85-departamento-evolucion.html"},
    ]
    pie = ctx.pie(spec)

    for anio in ctx.anios_cerrados:
        for medida in spec["opciones_medida"]:
            for categoria in h_categorias_con_total(ctx, spec, medida):
                elemento = h_ranking(ctx, spec, pie,
                                     valores_filtro={"anio": str(anio), "medida": medida,
                                                     "categoria": categoria},
                                     anio=anio, medida=medida, categoria=categoria,
                                     items=[(g, hechos.nombre[g],
                                             hechos.total_depto(recorte, anio, g, categoria, medida),
                                             hechos.total_depto(recorte, anio, g, categoria,
                                                                otra_medida(medida)))
                                            for g in deptos],
                                     etiqueta_columna="Departamento",
                                     anterior=lambda g, c=categoria, m=medida:
                                         hechos.total_depto(recorte, anio - 1, g, c, m))
                if elemento is None:
                    continue
                clave = "|".join([str(anio), medida, categoria])
                vista["combos"][clave] = {"elementos": [elemento]}
    return vista


def otra_medida(medida):
    return "documentos" if medida == "cabezas" else "cabezas"


def h_categorias_con_total(ctx, spec, medida):
    """Las categorias que tiene sentido ofrecer para esa medida.

    Con `documentos` solo existe el total: el mismo DTE puede amparar varias categorias, asi que
    la fuente no lo abre. Las combinaciones que faltan las explica `sin_combinacion`, en vez de
    devolver los numeros del total con un rotulo que diria algo falso.
    """
    if medida == "documentos":
        return [c for c in spec["opciones_categoria"] if c == "Total"]
    return list(spec["opciones_categoria"])


def h_ranking(ctx, spec, pie, valores_filtro, anio, medida, categoria, items,
              etiqueta_columna, anterior=None):
    """Cuadro de ranking: barras horizontales + tabla. `items` = [(id, nombre, valor, otro)]."""
    con_dato = [(i, n, v, o) for i, n, v, o in items if v]
    if not con_dato:
        return None
    total = sum(v for _, _, v, _ in con_dato)
    ordenados = sorted(con_dato, key=lambda t: (-t[2], pr.clave_alfabetica(t[1])))
    puesto_de = puestos([(i, v) for i, _, v, _ in ordenados])
    unidad = hac.UNIDAD[medida]

    filas = [{"total": True, "celdas": h_celdas_fila(
        spec, "", "Total provincia",
        ctx.texto(sum(v for _, _, v, _ in con_dato)),
        ctx.texto(sum(o or 0 for _, _, _, o in con_dato)),
        medida, "100,0%", "")}]
    for ident, nombre, valor, otro in ordenados:
        variacion = ""
        if anterior is not None:
            previo = anterior(ident)
            variacion = texto_variacion(valor / previo - 1) if previo else "S/D"
        filas.append({"id": ident, "celdas": h_celdas_fila(
            spec, "%d°" % puesto_de[ident], nombre, ctx.texto(valor), ctx.texto(otro),
            medida, participacion_texto(valor, total), variacion)})
    barras = [{"n": nombre, "v": valor, "t": ctx.texto(valor) + " " + h_unidad_texto(medida),
               "extra": participacion_texto(valor, total) + " del total"}
              for _, nombre, valor, _ in ordenados]
    return {
        "clase": "grafico",
        "titulo": ctx.titulo(spec, valores_filtro),
        "subtitulo": ctx.subtitulo_unidad(unidad, categoria),
        "unidad": unidad,
        "pie": pie,
        "columnas": h_columnas(spec, etiqueta_columna),
        "filas": filas,
        "barras": barras,
        "color": ctx.colores.solido(medida),
        "eje": ctx.eje([b["v"] for b in barras], unidad),
        "nota": "",
    }


def h_columnas(spec, etiqueta_columna):
    columnas = []
    for columna in spec["columnas_tabla"]:
        campo = columna["campo"]
        etiqueta = etiqueta_columna if campo in H_CAMPOS_NOMBRE else columna["etiqueta"]
        columnas.append({"etiqueta": etiqueta,
                         "num": campo not in H_CAMPOS_NOMBRE and campo != "puesto"})
    return columnas


H_CAMPOS_NOMBRE = ("departamento", "motivo", "provincia_destino", "provincia_origen",
                   "categoria", "anio", "mes_etiqueta")


def h_celdas_fila(spec, puesto, nombre, texto_medida, texto_otra, medida, participacion,
                  variacion):
    """Arma la fila en el orden de columnas que declara el spec, sin adivinar."""
    celdas = []
    for columna in spec["columnas_tabla"]:
        campo = columna["campo"]
        if campo == "puesto":
            celdas.append(puesto)
        elif campo in H_CAMPOS_NOMBRE:
            celdas.append(nombre)
        elif campo == medida:
            celdas.append(texto_medida)
        elif campo in ("cabezas", "documentos"):
            celdas.append(texto_otra)
        elif campo.startswith("participacion"):
            celdas.append(participacion)
        elif campo.startswith("variacion"):
            celdas.append(h_celda_variacion(variacion))
        else:
            celdas.append("")
    return celdas


def h_celda_variacion(texto):
    if not texto or texto == "S/D":
        return {"t": texto or "", "c": "sd"}
    clase = "var-pos" if texto.startswith("+") else ("var-neg" if texto.startswith("-")
                                                     else "var-cero")
    return {"t": texto, "c": clase}


# --------------------------------------------------------------------------
# 85-mapa-movimientos-departamento
# --------------------------------------------------------------------------
def construir_hacienda_mapa(ctx, spec):
    """Coropleta departamental + ranking linkeado, igual que el mapa de cultivos."""
    hechos = ctx.hechos
    recorte = h_recorte_de(spec)
    vista = vista_base(ctx, spec, "mapa.html", [
        h_filtro_anio(ctx), h_filtro_medida(ctx, spec), h_filtro_categoria(ctx, spec),
    ])
    vista["sin_combinacion"] = SIN_CATEGORIA_EN_DOCUMENTOS
    vista["enlaces"] = [
        {"texto": "Ranking completo", "href": "85-ranking-departamento-origen.html"},
        {"texto": "Matriz de origen y destino", "href": "85-matriz-od-interna.html"},
    ]
    pie = ctx.pie(spec)
    advertencia = limpiar(
        ctx.protocolo["mapa"]["escala"]["advertencia_obligatoria_en_pantalla"]["texto"])

    nombres_mapa = dict(hechos.nombre)
    for geo_id, nombre in nombres_extra_geojson().items():
        nombres_mapa.setdefault(geo_id, nombre)
    todos = sorted(nombres_mapa_solo_deptos(nombres_mapa))

    for anio in ctx.anios_cerrados:
        for medida in spec["opciones_medida"]:
            for categoria in h_categorias_con_total(ctx, spec, medida):
                unidad = hac.UNIDAD[medida]
                deptos, con_dato = [], []
                for geo in todos:
                    valor = hechos.total_depto(recorte, anio, geo, categoria, medida)
                    otro = hechos.total_depto(recorte, anio, geo, categoria, otra_medida(medida))
                    fila = {"id": geo, "nombre": nombres_mapa[geo], "v": valor,
                            "tooltip": [[hac.ETIQUETA_MEDIDA[medida], ctx.texto(valor)],
                                        [hac.ETIQUETA_MEDIDA[otra_medida(medida)],
                                         ctx.texto(otro)]]}
                    deptos.append(fila)
                    if valor:
                        con_dato.append((geo, nombres_mapa[geo], valor))
                if not con_dato:
                    continue
                escala = pr.quintiles([v for _, _, v in con_dato])
                rampa = ctx.colores.rampa(medida)
                for fila in deptos:
                    if not fila["v"]:
                        fila["v"] = None
                        fila["color"] = ctx.colores.sin_dato
                        fila["borde"] = ctx.protocolo["mapa"]["sin_dato"]["borde"]
                    else:
                        fila["color"] = rampa[min(pr.clase_de(fila["v"], escala["cortes"]),
                                                  len(rampa)) - 1]

                valores_filtro = {"anio": str(anio), "medida": medida, "categoria": categoria}
                total = hechos.total_anual(recorte, anio, categoria, medida)
                ordenados = ordenar_desc(con_dato)
                puesto_de = puestos([(g, v) for g, _, v in ordenados])
                elemento_mapa = {
                    "clase": "mapa",
                    "titulo": ctx.titulo(spec, valores_filtro),
                    "subtitulo": ctx.subtitulo_unidad(unidad, categoria),
                    "unidad": unidad,
                    "pie": pie,
                    "geojson": GEOJSON,
                    "aspecto": aspecto_mapa(), "relacion": relacion_mapa(),
                    "advertencia": advertencia,
                    "deptos": [{"id": f["id"], "nombre": f["nombre"], "v": f["v"],
                                "color": f["color"], "borde": f.get("borde"),
                                "tooltip": f["tooltip"]} for f in deptos],
                    "leyenda": h_leyenda_mapa(ctx, deptos, escala, medida, rampa),
                    "ficha": url_de_vista(ctx, "85-departamento-evolucion", "?departamento="),
                    "total": "Total de la provincia: %s %s" % (ctx.texto(total),
                                                               h_unidad_texto(medida)),
                }
                elemento_tabla = {
                    "clase": "tabla",
                    "titulo": ctx.titulo(spec, valores_filtro, tipo="ranking", grafico=None),
                    "subtitulo": ctx.subtitulo_unidad(unidad, categoria),
                    "unidad": unidad,
                    "pie": pie,
                    "columnas": [{"etiqueta": "Puesto", "num": False},
                                 {"etiqueta": "Departamento", "num": False},
                                 {"etiqueta": hac.ETIQUETA_MEDIDA[medida], "num": True},
                                 {"etiqueta": "% de la provincia", "num": True}],
                    "filas": [{"id": g, "celdas": ["%d°" % puesto_de[g], n, ctx.texto(v),
                                                   participacion_texto(v, total)]}
                              for g, n, v in ordenados],
                    "nota": h_nota_sin_movimiento([f["nombre"] for f in deptos if f["v"] is None]),
                }
                clave = "|".join([str(anio), medida, categoria])
                vista["combos"][clave] = {"elementos": [elemento_mapa, elemento_tabla]}
    return vista


def h_leyenda_mapa(ctx, deptos, escala, medida, rampa):
    """La misma leyenda de cinco tramos contiguos que el mapa de cultivos; lo unico propio es
    el encabezado, que nombra la unidad de esta base."""
    return {"encabezado": hac.NOMBRE_EJE[hac.UNIDAD[medida]],
            "clases": clases_de_la_escala(ctx, deptos, escala, rampa)}


def h_nota_sin_movimiento(nombres):
    if not nombres:
        return ""
    return ("Sin movimientos registrados en esta combinación: %s."
            % pr.unir_lista(sorted(nombres, key=pr.clave_alfabetica),
                            {"separador_lista": ", ", "ultimo_de_lista": " y "}))


# --------------------------------------------------------------------------
# 85-departamento-evolucion
# --------------------------------------------------------------------------
def construir_hacienda_departamento(ctx, spec):
    """JC f80: 'HACER LOS 5 AÑOS POR DEPARTAMENTO', con variaciones (f81)."""
    hechos = ctx.hechos
    recorte = h_recorte_de(spec)
    deptos = hechos.deptos_con_movimiento(recorte)
    defecto = h_departamento_de_mas_movimiento(ctx, recorte, deptos)
    vista = vista_base(ctx, spec, "serie.html", [
        h_filtro_departamento(ctx, deptos, defecto),
        h_filtro_medida(ctx, spec),
        h_filtro_apertura(ctx, spec),
    ])
    vista["sin_combinacion"] = SIN_CATEGORIA_EN_DOCUMENTOS
    vista["enlaces"] = [{"texto": "Ranking de departamentos",
                         "href": "85-ranking-departamento-origen.html"}]
    pie = ctx.pie(spec)
    anios = ctx.anios_cerrados

    for geo in deptos:
        for medida in spec["opciones_medida"]:
            unidad = hac.UNIDAD[medida]
            for apertura in spec["opciones_apertura"]:
                totales = [hechos.total_depto(recorte, a, geo, "Total", medida) for a in anios]
                if all(not v for v in totales):
                    continue
                if apertura == "total":
                    textos, extras = h_textos_y_variacion(ctx, totales, h_unidad_texto(medida))
                    series = [{"nombre": hac.ETIQUETA_MEDIDA[medida], "tipo": "bar", "eje": 0,
                               "apilado": False, "color": ctx.colores.solido(medida),
                               "v": totales, "t": textos, "extra": extras}]
                    resumen = h_variaciones(ctx, totales) + [
                        {"etiqueta": "Participación provincial %d" % anios[-1],
                         "valor": participacion_texto(
                             totales[-1],
                             hechos.total_anual(recorte, anios[-1], "Total", medida))}]
                else:
                    categorias = h_categorias_visibles(ctx, medida)
                    if not categorias:
                        continue
                    series, resumen = [], []
                    for categoria in categorias:
                        valores = [hechos.total_depto(recorte, a, geo, categoria, medida)
                                   for a in anios]
                        if all(not v for v in valores):
                            continue
                        series.append({
                            "nombre": categoria, "tipo": "bar", "eje": 0, "apilado": True,
                            "color": ctx.color_categoria[categoria], "v": valores,
                            "t": [ctx.texto(v) + " " + h_unidad_texto(medida) for v in valores],
                            "extra": [participacion_texto(v, totales[i]) + " del departamento"
                                      for i, v in enumerate(valores)]})
                elemento = {
                    "clase": "grafico",
                    "titulo": ctx.titulo(spec, {"departamento": geo, "medida": medida,
                                                "apertura": apertura}, anios),
                    "subtitulo": ctx.subtitulo_unidad(unidad),
                    "unidad": unidad,
                    "pie": pie,
                    "grafico": "barras-apiladas" if apertura == "categoria" else "barras",
                    "x": [str(a) for a in anios],
                    "series": series,
                    "eje": ctx.eje(totales, unidad),
                    "eje2": None,
                    "resumen": resumen,
                    "nota": nota_total_vs_categorias(ctx, apertura),
                }
                vista["combos"]["|".join([geo, medida, apertura])] = {"elementos": [elemento]}
    return vista


def h_departamento_de_mas_movimiento(ctx, recorte, deptos):
    """Default calculado, no escrito: el que mas movio en el año por defecto. Si el dato cambia,
    cambia el default (mismo criterio que en la base 9)."""
    totales = [(g, ctx.hechos.nombre[g],
                ctx.hechos.total_depto(recorte, ctx.anio_defecto, g, "Total", "cabezas") or 0.0)
               for g in deptos]
    return ordenar_desc(totales)[0][0]


# --------------------------------------------------------------------------
# 85-estacionalidad-mensual
# --------------------------------------------------------------------------
def construir_hacienda_estacionalidad(ctx, spec):
    """JC f45: 'MENSUALIZAR LOS MISMOS CUADROS PARA ESTABLECER ESTACIONALIDAD'.

    Una linea por año y los 12 meses en el eje X. Si los 53 meses se apilaran en una sola linea
    corrida, el patron estacional se perderia adentro de la tendencia.
    """
    hechos = ctx.hechos
    vista = vista_base(ctx, spec, "serie.html", [
        h_filtro_medida(ctx, spec), h_filtro_recorte(ctx, spec), h_filtro_categoria(ctx, spec),
    ])
    vista["sin_combinacion"] = SIN_CATEGORIA_EN_DOCUMENTOS
    vista["advertencias"] = [limpiar(a["texto_en_pantalla"]) for a in spec["advertencias"]]
    pie = ctx.pie(spec)
    # Aca el año en curso SI entra: cada mes se compara contra el mismo mes de los otros años.
    anios = ctx.anios
    colores_anio = ctx.colores.por_categoria([str(a) for a in anios])

    for medida in spec["opciones_medida"]:
        unidad = hac.UNIDAD[medida]
        for recorte in spec["opciones_recorte"]:
            for categoria in h_categorias_con_total(ctx, spec, medida):
                series, todos = [], []
                for anio in anios:
                    valores = [hechos.total_mes(recorte, anio, m, categoria, medida)
                               for m in range(1, 13)]
                    if all(v is None for v in valores):
                        continue
                    total_anio = hechos.total_anual(recorte, anio, categoria, medida)
                    todos.extend(v for v in valores if v is not None)
                    series.append({
                        "nombre": str(anio) + (" (hasta mayo)" if anio == ctx.anio_en_curso
                                               else ""),
                        "tipo": "line", "eje": 0, "apilado": False,
                        "color": colores_anio[str(anio)],
                        "punteada": anio == ctx.anio_en_curso,
                        "v": valores,
                        "t": [ctx.texto(v) + " " + h_unidad_texto(medida) for v in valores],
                        "extra": [participacion_texto(v, total_anio) + " del año"
                                  for v in valores]})
                if not series:
                    continue
                elemento = {
                    "clase": "grafico",
                    "titulo": ctx.titulo(spec, {"medida": medida, "recorte": recorte},
                                         [str(a) for a in anios]),
                    "subtitulo": ctx.subtitulo_unidad(unidad, categoria),
                    "unidad": unidad,
                    "pie": pie,
                    "grafico": "lineas",
                    "x": list(MESES_CORTOS),
                    "series": series,
                    "eje": ctx.eje(todos, unidad),
                    "eje2": None,
                    "resumen": [],
                    "nota": "",
                }
                clave = "|".join([medida, recorte, categoria])
                vista["combos"][clave] = {"elementos": [elemento]}
    return vista


# --------------------------------------------------------------------------
# 85-movimientos-por-motivo
# --------------------------------------------------------------------------
def construir_hacienda_motivo(ctx, spec):
    """JC f156-f180: por que se mueve la hacienda, con el mismo cuadro para los tres recortes."""
    hechos = ctx.hechos
    vista = vista_base(ctx, spec, "ranking.html", [
        h_filtro_anio(ctx), h_filtro_recorte(ctx, spec), h_filtro_medida(ctx, spec),
    ])
    aviso = spec["advertencias"][0]
    pie = ctx.pie(spec)

    for anio in ctx.anios_cerrados:
        for recorte in spec["opciones_recorte"]:
            for medida in spec["opciones_medida"]:
                items = [(m, m, hechos.total_motivo(recorte, anio, m, "Total", medida),
                          hechos.total_motivo(recorte, anio, m, "Total", otra_medida(medida)))
                         for m in hechos.motivos[recorte]]
                elemento = h_ranking(
                    ctx, spec, pie,
                    valores_filtro={"anio": str(anio), "recorte": recorte, "medida": medida},
                    anio=anio, medida=medida, categoria="Total", items=items,
                    etiqueta_columna="Motivo")
                if elemento is None:
                    continue
                if recorte == aviso["aplica_cuando"].split("=")[-1].strip():
                    elemento["nota"] = limpiar(aviso["texto_en_pantalla"])
                clave = "|".join([str(anio), recorte, medida])
                vista["combos"][clave] = {"elementos": [elemento]}
    return vista


# --------------------------------------------------------------------------
# 85-extraccion-por-provincia-destino / 85-introduccion-por-provincia-origen
# --------------------------------------------------------------------------
def construir_hacienda_contraparte(ctx, spec):
    """A que provincias va la hacienda que sale, y de cuales viene la que entra.

    Las dos vistas son la misma con el universo cambiado. Las dos salen detras del gate hasta
    que Francisco decida: ver _comunes-base-85.sensibilidad.
    """
    hechos = ctx.hechos
    recorte = h_recorte_de(spec)
    vista = vista_base(ctx, spec, "ranking.html", [
        h_filtro_anio(ctx), h_filtro_medida(ctx, spec), h_filtro_categoria(ctx, spec),
    ])
    vista["sin_combinacion"] = SIN_CATEGORIA_EN_DOCUMENTOS
    otra = ("85-introduccion-por-provincia-origen" if recorte == "extraccion"
            else "85-extraccion-por-provincia-destino")
    vista["enlaces"] = [{"texto": "Ver el flujo en el otro sentido", "href": otra + ".html"}]
    pie = ctx.pie(spec)
    etiqueta = "Provincia de destino" if recorte == "extraccion" else "Provincia de origen"

    for anio in ctx.anios_cerrados:
        for medida in spec["opciones_medida"]:
            for categoria in h_categorias_con_total(ctx, spec, medida):
                items = [(p, p,
                          hechos.total_contraparte(recorte, anio, p, categoria, medida),
                          hechos.total_contraparte(recorte, anio, p, categoria,
                                                   otra_medida(medida)))
                         for p in hechos.contrapartes[recorte]]
                elemento = h_ranking(
                    ctx, spec, pie,
                    valores_filtro={"anio": str(anio), "medida": medida, "categoria": categoria},
                    anio=anio, medida=medida, categoria=categoria, items=items,
                    etiqueta_columna=etiqueta,
                    anterior=lambda p, c=categoria, m=medida:
                        hechos.total_contraparte(recorte, anio - 1, p, c, m))
                if elemento is None:
                    continue
                clave = "|".join([str(anio), medida, categoria])
                vista["combos"][clave] = {"elementos": [elemento]}
    return vista


# --------------------------------------------------------------------------
# 85-balance-introduccion-extraccion
# --------------------------------------------------------------------------
def construir_hacienda_balance(ctx, spec):
    """JC f36-f42: lo que entra menos lo que sale, por categoria.

    Se dibuja con dos series y no con una: una barra positiva y una negativa son dos lecturas
    distintas (la provincia recibio / la provincia entrego) y el color tiene que decirlo. Con
    una sola serie ECharts pinta todas las barras del mismo color y el signo hay que buscarlo
    en el eje.
    """
    hechos = ctx.hechos
    vista = vista_base(ctx, spec, "serie.html", [h_filtro_anio(ctx)])
    pie = ctx.pie(spec)
    colores = ctx.protocolo["tablas"]["colores_de_variacion"]
    categorias = ["Total"] + ctx.categorias

    for anio in ctx.anios_cerrados:
        entran, salen, balances = [], [], []
        for categoria in categorias:
            entra = hechos.total_anual("introduccion", anio, categoria, "cabezas") or 0.0
            sale = hechos.total_anual("extraccion", anio, categoria, "cabezas") or 0.0
            entran.append(entra)
            salen.append(sale)
            balances.append(entra - sale)
        if not any(balances):
            continue
        textos = [ctx.texto(b) + " cabezas" for b in balances]
        extras = ["entran %s, salen %s" % (ctx.texto(entran[i]), ctx.texto(salen[i]))
                  for i in range(len(categorias))]
        series = [
            # Las dos series se apilan aunque no se sumen nunca: cada categoria tiene valor en
            # una sola de las dos, y apilarlas hace que la barra quede centrada sobre su
            # etiqueta en vez de correrse a un costado dejando el hueco de la otra serie.
            {"nombre": "Entra más de lo que sale", "tipo": "bar", "eje": 0, "apilado": True,
             "color": colores["positivo"],
             "v": [b if b > 0 else None for b in balances], "t": textos, "extra": extras},
            {"nombre": "Sale más de lo que entra", "tipo": "bar", "eje": 0, "apilado": True,
             "color": colores["negativo"],
             "v": [b if b <= 0 else None for b in balances], "t": textos, "extra": extras},
        ]
        elemento = {
            "clase": "grafico",
            "titulo": ctx.titulo(spec, {"anio": str(anio)}),
            "subtitulo": ctx.subtitulo_unidad("cabezas"),
            "unidad": "cabezas",
            "pie": pie,
            "grafico": spec["grafico"],
            "x": list(categorias),
            "series": series,
            "eje": ctx.eje(balances, "cabezas"),
            "eje2": None,
            "resumen": [
                {"etiqueta": "Entraron a la provincia", "valor": ctx.texto(entran[0])},
                {"etiqueta": "Salieron de la provincia", "valor": ctx.texto(salen[0])},
                {"etiqueta": "Balance", "valor": ctx.texto(balances[0])},
            ],
            "nota": h_lectura_del_balance(ctx, categorias, balances),
        }
        vista["combos"][str(anio)] = {"elementos": [elemento]}
    return vista


def h_lectura_del_balance(ctx, categorias, balances):
    """El balance cuenta que tipo de provincia ganadera es Santiago. Vale la pena decirlo con
    palabras y no solo con barras, pero SIN inventar: las categorias salen del propio dato."""
    entran = [c for c, b in zip(categorias, balances) if c != "Total" and b > 0]
    salen = [c for c, b in zip(categorias, balances) if c != "Total" and b < 0]
    if not entran or not salen:
        return ""
    lista = lambda xs: pr.unir_lista([pr.minuscula_inicial(x) for x in xs],
                                     {"separador_lista": ", ", "ultimo_de_lista": " y "})
    return ("Entran más de las que salen: %s. Salen más de las que entran: %s."
            % (lista(entran), lista(salen)))


# --------------------------------------------------------------------------
# 85-matriz-od-interna
# --------------------------------------------------------------------------
def construir_hacienda_matriz(ctx, spec):
    """JC f84-f113: 'COMPLETAR TODA LA MATRIZ'. 27x27 celdas por año y por categoria.

    Se renderiza como MATRIZ con intensidad de color, no como diagrama de cintas: con 27
    origenes y 27 destinos un diagrama de flujos es ilegible, y ademas la matriz es la forma en
    que JC ya lo penso en su planilla.
    """
    hechos = ctx.hechos
    recorte = h_recorte_de(spec)
    presentacion = spec["presentacion_matriz"]
    deptos = sorted(hechos.deptos_con_movimiento(recorte),
                    key=lambda g: pr.clave_alfabetica(hechos.nombre[g]))
    vista = vista_base(ctx, spec, "flujo-od.html", [
        h_filtro_anio(ctx), h_filtro_medida(ctx, spec), h_filtro_categoria(ctx, spec),
    ])
    vista["sin_combinacion"] = SIN_CATEGORIA_EN_DOCUMENTOS
    # 729 celdas por combinacion y 40 combinaciones: el JSON entero pesa 800 KB y nadie mira
    # dos años a la vez. Se parte por año y la pagina baja el indice mas una parte.
    vista["particion"] = "anio"
    vista["enlaces"] = [{"texto": "Ver el mapa de salidas",
                         "href": "85-mapa-movimientos-departamento.html"}]
    pie = ctx.pie(spec)

    for anio in ctx.anios_cerrados:
        for medida in spec["opciones_medida"]:
            unidad = hac.UNIDAD[medida]
            for categoria in h_categorias_con_total(ctx, spec, medida):
                celdas = {}
                for origen in deptos:
                    for destino in deptos:
                        valor = hechos.total_od(anio, origen, destino, categoria, medida)
                        if valor:
                            celdas[(origen, destino)] = valor
                if not celdas:
                    continue
                escala = pr.quintiles(sorted(celdas.values()))
                rampa = ctx.colores.rampa(medida)
                filas = []
                for origen in deptos:
                    fila_celdas, suma = [], 0.0
                    for destino in deptos:
                        valor = celdas.get((origen, destino))
                        if valor is None:
                            fila_celdas.append(None)
                            continue
                        suma += valor
                        clase = min(pr.clase_de(valor, escala["cortes"]), len(rampa))
                        fila_celdas.append({
                            "t": ctx.texto(valor), "c": rampa[clase - 1],
                            "claro": clase >= 4,      # texto en blanco sobre los dos tonos oscuros
                            "d": "%s a %s" % (hechos.nombre[origen], hechos.nombre[destino]),
                            "diag": origen == destino})
                    filas.append({"n": hechos.nombre[origen], "celdas": fila_celdas,
                                  "total": ctx.texto(suma)})
                totales_columna = []
                for destino in deptos:
                    suma = sum(celdas.get((o, destino), 0.0) for o in deptos)
                    totales_columna.append(ctx.texto(suma))
                elemento = {
                    "clase": "tabla",
                    "titulo": ctx.titulo(spec, {"anio": str(anio), "medida": medida,
                                                "categoria": categoria}),
                    "subtitulo": ctx.subtitulo_unidad(unidad, categoria),
                    "unidad": unidad,
                    "pie": pie,
                    "esquina": "Sale de \\ Entra a",
                    "columnas": [hechos.nombre[g] for g in deptos],
                    "filas": filas,
                    "totales": {"n": "Total", "celdas": totales_columna,
                                "total": ctx.texto(sum(celdas.values()))},
                    "leyenda": h_leyenda_matriz(ctx, celdas, escala, medida, rampa),
                    "vacia": presentacion["celda_vacia"],
                    "nota": limpiar(presentacion["diagonal"]["nota"]),
                }
                clave = "|".join([str(anio), medida, categoria])
                vista["combos"][clave] = {"elementos": [elemento]}
    return vista


def h_leyenda_matriz(ctx, celdas, escala, medida, rampa):
    plantilla = ctx.protocolo["mapa"]["leyenda"]["plantilla_de_clase"]
    por_clase = {}
    for valor in celdas.values():
        por_clase.setdefault(min(pr.clase_de(valor, escala["cortes"]), len(rampa)), []).append(valor)
    clases = []
    for clase in sorted(por_clase, reverse=True):
        crudos = sorted(por_clase[clase])
        clases.append({"color": rampa[clase - 1], "conteo": "(%d)" % len(crudos),
                       "texto": (plantilla.replace("{minimo}", pr.fmt_numero(crudos[0]))
                                          .replace("{maximo}", pr.fmt_numero(crudos[-1])))})
    return {"encabezado": hac.NOMBRE_EJE[hac.UNIDAD[medida]], "clases": clases}


# --------------------------------------------------------------------------
# 85-tambos-engorde-corral
# --------------------------------------------------------------------------
def construir_hacienda_tambos(ctx, spec):
    """JC f214-f254. Con su advertencia en mayuscula: ya estan contados en los totales."""
    hechos = ctx.hechos
    vista = vista_base(ctx, spec, "serie.html", [
        {"id": "tipo_establecimiento", "etiqueta": "Establecimiento",
         "opciones": opciones(spec["opciones_tipo_establecimiento"]),
         "defecto": spec["defaults"]["tipo_establecimiento"]},
        h_filtro_apertura(ctx, spec, "desglose", "Apertura"),
    ])
    vista["advertencias"] = [limpiar(a["texto_en_pantalla"]) for a in spec["advertencias"]]
    pie = ctx.pie(spec)
    anios = ctx.anios_cerrados
    medidas = ["ingreso_establecimiento", "egreso_establecimiento"]

    for tipo in spec["opciones_tipo_establecimiento"]:
        for desglose in spec["opciones_desglose"]:
            if desglose == "total":
                eje_x = [str(a) for a in anios]
                columnas = [(a, None) for a in anios]
            else:
                # JC f250: solo las celdas con valor distinto de cero. Un eje con 20 barras en
                # cero no dice nada y ademas empuja el resto contra el margen.
                con_dato = [g for g in hechos.deptos
                            if any(hechos.establecimiento.get((a, tipo, g, m))
                                   for a in anios for m in medidas)]
                con_dato.sort(key=lambda g: (-sum(
                    hechos.establecimiento.get((a, tipo, g, m), 0.0)
                    for a in anios for m in medidas), pr.clave_alfabetica(hechos.nombre[g])))
                if not con_dato:
                    continue
                eje_x = [hechos.nombre[g] for g in con_dato]
                columnas = [(None, g) for g in con_dato]

            series, todos = [], []
            for medida in medidas:
                valores = []
                for anio, geo in columnas:
                    if anio is not None:
                        valores.append(hechos.establecimiento.get((anio, tipo, None, medida)))
                    else:
                        valores.append(sum(hechos.establecimiento.get((a, tipo, geo, medida), 0.0)
                                           for a in anios) or None)
                todos.extend(v for v in valores if v is not None)
                series.append({"nombre": hac.ETIQUETA_MEDIDA[medida], "tipo": "bar", "eje": 0,
                               "apilado": False, "color": ctx.colores.rampa(medida)[
                                   4 if medida == "egreso_establecimiento" else 2],
                               "v": valores,
                               "t": [ctx.texto(v) + " cabezas" for v in valores],
                               "extra": [""] * len(valores)})
            if not todos:
                continue
            elemento = {
                "clase": "grafico",
                "titulo": ctx.titulo(spec, {"tipo_establecimiento": tipo, "desglose": desglose},
                                     anios),
                "subtitulo": ctx.subtitulo_unidad("cabezas"),
                "unidad": "cabezas",
                "pie": pie,
                "grafico": "barras",
                "x": eje_x,
                "series": series,
                "eje": ctx.eje(todos, "cabezas"),
                "eje2": None,
                "resumen": h_resumen_establecimiento(ctx, tipo, anios, medidas),
                "nota": ("Suma de los %s años de la ventana." % len(anios)
                         if desglose != "total" else ""),
            }
            vista["combos"]["|".join([tipo, desglose])] = {"elementos": [elemento]}
    return vista


def h_resumen_establecimiento(ctx, tipo, anios, medidas):
    totales = {m: sum(ctx.hechos.establecimiento.get((a, tipo, None, m), 0.0) for a in anios)
               for m in medidas}
    return [{"etiqueta": "Ingresos del período", "valor": ctx.texto(totales[medidas[0]])},
            {"etiqueta": "Egresos del período", "valor": ctx.texto(totales[medidas[1]])},
            {"etiqueta": "Diferencia",
             "valor": ctx.texto(totales[medidas[0]] - totales[medidas[1]])}]


# ==========================================================================
# Familia DTV de hortalizas (bases 56 batata, 57 cebolla, 75 papa)
# Seccion Agricultura > Cultivos intensivos
# ==========================================================================
# Tres bases, un mart, una seccion: son la misma cosa contada por producto y el producto es un
# filtro. Las reglas de negocio viven en _comunes-dtv-hortalizas.yaml; los dos specs que se
# construyen aca son tablero-cultivos-intensivos y dtv-departamento-movimientos.
#
# Sobre `cantidad` (bultos): el mart la marca `agregable=false` y hasta el 23-sep-2026 no se
# sumaba en ningun lado. Desde esa fecha se suma en UN solo panel (el combo del tablero, que es
# lo que dibujo JC en su maqueta) y SIEMPRE junto con su composicion de acondicionamiento, que
# es la que decide si el eje puede decir "bolsas" o tiene que decir "bultos"
# (`composicion_de_bultos`). Fuera de ese panel sigue sin sumarse.
# La superficie estimada no es una medida del mart: es un calculo de JC sobre las toneladas
# (ver `dtv_valor`).

# La superficie estimada no es una medida del mart: es la formula de JC. Se trata como una
# medida mas en todo el resto del codigo, y el unico lugar donde existe la formula es
# `dtv_valor`.
SUPERFICIE_ESTIMADA = "superficie_estimada_ha"
DTV_UNIDAD = {"peso_tn": "tn", "movimientos": "dtv", SUPERFICIE_ESTIMADA: "ha"}
# Sufijo que se escribe al lado del numero en tooltips y celdas. No es la unidad del protocolo
# (esa es DTV_UNIDAD, la que nombra el subtitulo): es como lo escribe JC en su maqueta.
DTV_SUFIJO = {"peso_tn": "tn", "movimientos": "DTV", SUPERFICIE_ESTIMADA: "ha"}
DTV_ETIQUETA = {"peso_tn": "Toneladas movidas", "movimientos": "DTV emitidas",
                SUPERFICIE_ESTIMADA: "Superficie estimada"}
# `cantidad` (bultos) no entra en estos tres diccionarios a proposito: su rotulo NO es fijo,
# lo resuelve `composicion_de_bultos` contra el mart producto por producto. Un diccionario
# constante seria justamente el rotulo inventado que la fuente no sostiene.


class ContextoVegetales:
    """El mismo papel que `Contexto`, para la familia DTV de hortalizas. Misma interfaz publica.

    Se identifica por FAMILIA y no por numero de base: las tres bases comparten mart, modelo de
    analisis y titulos, asi que compartir contexto es lo que evita que se desincronicen.
    """

    familia = "dtv-hortalizas"

    def __init__(self, hechos, precios=None):
        # `precios` es el mart de la base 8 (precios mayoristas del MCBA). No es de esta
        # familia -son cotizaciones de un mercado, no declaraciones de transito- pero alimenta
        # UN panel de su tablero: el cuarto grafico de la maqueta "Agri 2". Viaja en este
        # contexto y no en uno propio porque no tiene pagina propia: sin el tablero de cultivos
        # intensivos, el panel de precios no existe.
        self.precios = precios
        self.protocolo = pr.cargar_protocolo()
        self.comunes = pr.cargar_comunes(self.familia)
        self.theme = pr.cargar_theme()
        self.navegacion = pr.cargar_yaml(os.path.join(DIR_SITE, "navegacion.yaml"))
        self.hechos = hechos
        self.colores = pr.Colores(self.protocolo, self.comunes, self.theme)
        self.notas = self.comunes["notas_metodologicas"]

        parametros = self.comunes["parametros"]
        self.productos = [p["valor"] for p in parametros["productos"]]
        self.etiqueta_producto = {p["valor"]: p["etiqueta"] for p in parametros["productos"]}
        self.producto_defecto = parametros["producto_por_defecto"]

        # La ventana se resuelve contra el mart, no contra una lista escrita a mano: los
        # Excels se rebajan de SharePoint en cada publicacion y una lista fija dejaria de
        # mostrar el año nuevo el dia que SENASA lo mande.
        ventana = self.comunes["ventana_anios"]
        self.anios = hechos.anios[-ventana["cantidad"]:]
        self.anio_defecto = self.anios[-1] if self.anios else None

        self.rendimientos = self.comunes["estimacion_superficie"]["rendimientos_kg_ha"]
        self.aclaracion_superficie = limpiar(
            self.comunes["estimacion_superficie"]["aclaracion_al_pie"])

        # Cobertura mensual por producto, resuelta contra el mart. La papa llega solo de
        # septiembre a diciembre (asi la entrega SENASA, no es un faltante) y eso cambia como
        # se lee CADA numero suyo: el rotulo viaja al titulo, a la tarjeta de contexto y a las
        # notas al pie. `recortes` es lo que el Titulador pone entre parentesis.
        self.meses_producto, self.cobertura = {}, {}
        for producto in self.productos:
            meses = hechos.meses_con_dato.get(producto) or []
            self.meses_producto[producto] = meses
            self.cobertura[producto] = rotulo_de_cobertura(meses)
        self.recortes = {p: ("(%s)" % r if r else None) for p, r in self.cobertura.items()}
        self._verificar_cobertura()

        self.titulador = pr.Titulador(self.protocolo, self.comunes, self.familia,
                                      recortes=self.recortes)

        # Como se rotula el eje de los bultos (la condicion con la que Francisco habilito
        # sumar `cantidad` el 23-sep-2026). El umbral y los nombres cortos son parametros de
        # negocio: viven en el spec de comunes, nunca en el codigo.
        self.rotulo_bultos = self.comunes["rotulo_de_bultos"]

        # Un color fijo por DEPARTAMENTO para las barras apiladas, asignado una sola vez sobre
        # los departamentos con movimiento de TODA la familia (no producto por producto): asi
        # ROBLES es del mismo color en cebolla, batata y papa. Es el caso
        # _protocolo-presentacion.colores.series_de_un_grafico (el color distingue categorias,
        # no magnitudes), con la paleta categorica del theme.
        con_dato = sorted({geo for producto in self.productos
                           for geo in hechos.deptos_con_movimiento(producto)})
        self.color_depto = self.colores.por_categoria(
            [hechos.nombre[geo] for geo in con_dato])

        self.iconos_cultivo = iconos_yaml()["cultivos"]

    def _verificar_cobertura(self):
        """Avisa (no corta) si el mart no coincide con la cobertura que declara el spec.

        No corta a proposito: el dia que SENASA mande los meses que faltan, el sitio tiene que
        publicarlos solo. Lo que no puede pasar es que el cambio ocurra en silencio.
        """
        esperada = self.comunes["cobertura_mensual"]["esperada_2026_09_23"]
        for producto in self.productos:
            declarada = esperada.get(producto)
            real = self.cobertura[producto] or "completa"
            if declarada is not None and declarada != real:
                print("[site] AVISO la cobertura mensual de %r cambio: el spec esperaba %r y "
                      "el mart trae %r. Actualizar _comunes-dtv-hortalizas.cobertura_mensual."
                      % (producto, declarada, real))

    # -- textos ---------------------------------------------------------
    def pie(self, spec):
        esperado = (spec.get("fuente") or {}).get("organismo_esperado")
        reales = sorted(self.hechos.fuentes)
        if esperado and reales != [esperado]:
            raise pr.ErrorDeProtocolo(
                "%s espera fuente %r y el mart trae %r" % (spec["slug_vista"], esperado, reales))
        return pr.pie_de_fuente(self.protocolo, reales,
                                (spec.get("fuente") or {}).get("publicacion"))

    def subtitulo_unidad(self, unidad):
        return pr.subtitulo_por_unidad(self.protocolo, unidad)

    def titulo(self, spec, valores, anios=None, tipo=None, grafico=None):
        return self.titulador.componer(
            spec, valores, self.hechos.nombre, campanias_efectivas=anios,
            ventanas={"ventana_anios": self.anios}, tipo=tipo, grafico=grafico)

    def notas_de(self, spec, extra=()):
        ids = list(spec.get("notas_metodologicas") or []) + list(extra)
        vistas, salida = set(), []
        for nota_id in ids:
            if nota_id in vistas or nota_id not in self.notas:
                continue
            vistas.add(nota_id)
            nota = self.notas[nota_id]
            salida.append({"titulo": nota["titulo"], "texto": limpiar(nota["texto"])})
        return salida

    def periodo_de(self, producto, anio):
        """"Año 2025" o "Año 2025 · septiembre a diciembre".

        Regla dura de la familia: ningun rotulo de papa puede sugerir un año completo.
        """
        texto = "Año %d" % anio
        rotulo = self.cobertura.get(producto)
        return "%s · %s" % (texto, rotulo) if rotulo else texto

    # -- numeros ---------------------------------------------------------
    def texto(self, valor, medida="peso_tn"):
        """Toneladas y DTV son medidas de la propia declaracion, no estimaciones: se muestran
        completas. La superficie estimada va sin decimales: el kilo de precision no lo tiene."""
        if valor is None:
            return "S/D"
        return pr.fmt_numero(valor, 0)

    def con_unidad(self, valor, medida):
        if valor is None:
            return "S/D"
        return "%s %s" % (self.texto(valor, medida), DTV_SUFIJO[medida])

    def eje(self, valores, unidad):
        limpios = [v for v in valores if v is not None]
        marcas = pr.marcas_eje(min(limpios + [0.0]), max(limpios + [0.0]))
        etiquetas = {clave_js(m): pr.fmt_numero(m, 0) for m in marcas["marcas"]}
        return {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
                "etiquetas": etiquetas, "nombre": veg.NOMBRE_EJE[unidad],
                "minimo": minimo_rotuladas()}

    def eje_secundario(self, valores, unidad, intervalos):
        limpios = [v for v in valores if v is not None]
        marcas = pr.marcas_eje_secundario(min(limpios + [0.0]), max(limpios + [0.0]), intervalos)
        etiquetas = {clave_js(m): pr.fmt_numero(m, 0) for m in marcas["marcas"]}
        return {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
                "etiquetas": etiquetas, "nombre": veg.NOMBRE_EJE[unidad],
                "minimo": minimo_rotuladas()}


def rotulo_de_cobertura(meses):
    """"septiembre a diciembre" cuando el producto no tiene los doce meses; None si los tiene.

    Sale del MART, no de un texto escrito a mano: el dia que la fuente mande los meses que
    faltan, el rotulo desaparece solo y ningun cartel queda mintiendo.
    """
    if not meses or len(meses) >= 12:
        return None
    nombres = [veg.MESES[m - 1] for m in meses]
    if meses == list(range(meses[0], meses[-1] + 1)):
        return "%s a %s" % (nombres[0], nombres[-1])
    return pr.unir_lista(nombres, {"separador_lista": ", ", "ultimo_de_lista": " y "})


# --------------------------------------------------------------------------
# Valores: la unica puerta a los numeros de la familia
# --------------------------------------------------------------------------
def dtv_valor(ctx, producto, anio, medida, geo=None, mes=None):
    """Un numero de la familia, con el ambito y el grano que se le pidan.

    `geo=None` es el total provincial, que se calcula SUMANDO departamentos de origen (el mart
    no trae fila provincial). `superficie_estimada_ha` no es una medida del mart: es la formula
    de JC (kilos de las DTV sobre el rendimiento promedio del cultivo), y los rendimientos son
    parametros de negocio que viven en _comunes-dtv-hortalizas, nunca en el codigo.
    """
    if medida == SUPERFICIE_ESTIMADA:
        toneladas = dtv_valor(ctx, producto, anio, "peso_tn", geo, mes)
        if toneladas is None:
            return None
        return toneladas * 1000.0 / ctx.rendimientos[producto]
    hechos = ctx.hechos
    if mes is not None:
        if geo is not None:
            return hechos.total_depto_mes(producto, anio, geo, mes, medida)
        return hechos.total_mes(producto, anio, mes, medida)
    if geo is not None:
        return hechos.total_depto(producto, anio, geo, medida)
    return hechos.total_anual(producto, anio, medida)


# --------------------------------------------------------------------------
# Filtros de la familia
# --------------------------------------------------------------------------
def dtv_filtro_anio(ctx):
    """El año es el periodo y va en la barra de la cabecera, en chips cortos."""
    return {"id": "anio", "etiqueta": "Año", "zona": "periodo",
            "opciones": [{"v": str(a), "t": str(a), "corto": str(a)[2:]}
                         for a in getattr(ctx, "anios_filtro", ctx.anios)],
            "defecto": str(ctx.anio_defecto)}


def dtv_filtro_producto(ctx, zona):
    """El selector de producto, con icono, en la zona que le declare el spec.

    Sin opcion "Todos" (_comunes-dtv-hortalizas.parametros.incluye_todos): la hoja Modelo
    analisis de JC pide visualizacion POR PRODUCTO, y un agregado de cebolla + batata + papa
    mezclaria tres cadenas comerciales y tres rendimientos distintos.
    """
    lista = con_iconos_de_cultivo(
        ctx, opciones(ctx.productos, ctx.etiqueta_producto))
    return {"id": "producto", "etiqueta": "Producto", "zona": zona,
            "opciones": lista, "defecto": ctx.producto_defecto}


def dtv_filtro_producto_en_paneles(ctx, declarado):
    """El MISMO filtro de producto, dibujado dentro de dos paneles con rotulos distintos.

    Es lo que dibuja JC en la maqueta "Agri 2" y lo que pidio Francisco el 23-sep-2026: el
    cuadro de DTV tiene su fila de chips ("DTV Cebolla", "DTV Batata", "DTV Papa") y el de
    estimaciones la suya ("Cebolla", "Batata", "Papa"). No hay selector global arriba.

    UN solo filtro, dos dibujos: la clave de la combinacion se arma con `producto` una sola
    vez y comun.js mantiene en sincronia todos los controles que declaran el mismo
    `data-filtro`. Dos filtros separados se podrian desincronizar; uno dibujado dos veces, no.

    El rotulo de cada fila sale del spec (`selectores.producto.paneles[].rotulo`), con
    `{producto}` como unico slot: la palabra "DTV" no se escribe en el codigo.
    """
    base = dtv_filtro_producto(ctx, "panel")
    copias = []
    for destino in declarado["paneles"]:
        plantilla = destino["rotulo"]
        copias.append({
            "panel": destino["panel"],
            "opciones": [dict(opcion, t=titulo_literal(plantilla, producto=opcion["t"]))
                         for opcion in base["opciones"]],
        })
    base["paneles"] = copias
    return base


def dtv_filtro_departamento(ctx):
    """Ambito: el total provincial y los 27 departamentos.

    Van los 27 y no solo los que tienen DTV: asi el clic sobre un departamento del mapa sin
    movimiento llega a una pagina que DICE que no hay declaraciones, en vez de quedarse mudo
    en el ambito anterior. La cobertura baja es el dato, no un faltante.
    """
    valores = ["provincia"] + list(ctx.hechos.deptos)
    etiquetas = {"provincia": "Total provincia"}
    for geo in ctx.hechos.deptos:
        etiquetas[geo] = ctx.hechos.nombre[geo]
    return {"id": "departamento", "etiqueta": "Ámbito",
            "opciones": opciones(valores, etiquetas), "defecto": "provincia"}


# --------------------------------------------------------------------------
# Paneles del tablero (la grilla 2x2 de la hoja "Agri 2" de JC)
# --------------------------------------------------------------------------
# Cuatro paneles y ni uno mas, los que JC dibujo en su maqueta:
#
#   combo             barras de bultos + linea de toneladas, por año, dos ejes  (chart9)
#   apiladas          toneladas por departamento de origen, apiladas por año    (chart10)
#   precios-mcba      declarado y NO dibujado: la base 8 no tiene mart          (chart8)
#   tabla-superficie  estimaciones de superficies cosechadas, por departamento  (sin grafico)
#
# El panel `precios-mcba` no se construye aca: no tiene datos, es estatico y lo dibuja
# Tablero.tsx desde el JSON de la pagina.


def composicion_de_bultos(ctx, producto, geo=None):
    """(rotulo del eje, nota de composicion) para los bultos declarados de un producto.

    Con `geo` mira la mezcla de ESE departamento de origen y no la de la provincia: un cuadro
    departamental no puede heredar un rotulo que su propio dato no sostiene.

    Los dos salen del MART, nunca de un texto fijo. Es la condicion con la que Francisco
    habilito sumar `cantidad` el 23-sep-2026: el eje solo puede decir "bolsas" si la fuente lo
    sostiene, y la nota al pie tiene que mostrar de que esta hecha la mezcla. La regla y el
    umbral viven en _comunes-dtv-hortalizas.rotulo_de_bultos; aca solo se aplican.

    Si manda SENASA un año con otra mezcla, el rotulo cambia solo en la proxima publicacion.
    """
    regla = ctx.rotulo_bultos
    partes = ctx.hechos.composicion_acondicionamiento(producto, ctx.anios, geo)
    if not partes:
        return None, None
    total = sum(valor for _, valor in partes)
    principal, mayor = partes[0]
    if mayor / total >= regla["umbral_bolsas"] and principal in regla["nombre_corto"]:
        rotulo = regla["nombre_corto"][principal]
    else:
        rotulo = regla["generico"]
    # Los tres formatos mas pesados con su participacion, y el resto agrupado. Se escriben con
    # el nombre TAL COMO lo declara la fuente ("Bolsas/Bolsitas", "Big-bags"): renombrarlos
    # seria interpretar.
    detalle = ["%s %s" % (nombre, pr.fmt_pct(valor / total * 100, 1))
               for nombre, valor in partes[:3]]
    resto = sum(valor for _, valor in partes[3:])
    if resto:
        detalle.append("otros formatos %s" % pr.fmt_pct(resto / total * 100, 1))
    nota = "Composición de los bultos declarados: %s." % pr.unir_lista(
        detalle, {"separador_lista": ", ", "ultimo_de_lista": " y "})
    if rotulo == regla["generico"]:
        nota += (" El eje dice «%s» y no «bolsas» porque ningún formato llega al %s del total."
                 % (regla["generico"], pr.fmt_pct(regla["umbral_bolsas"] * 100, 0)))
    return rotulo, nota


def producto_con_recorte(ctx, producto):
    """"Cebolla" o "Papa (septiembre a diciembre)".

    Al salir la tarjeta de contexto (la maqueta no la tiene), el parentesis de cobertura es lo
    que hace que ningun numero de papa se pueda leer como un año completo. Va en el titulo de
    los TRES cuadros con datos, no en uno solo.
    """
    etiqueta = ctx.etiqueta_producto[producto]
    recorte = ctx.recortes.get(producto)
    return "%s %s" % (etiqueta, recorte) if recorte else etiqueta


def nota_de_cobertura_mensual(ctx, producto):
    """La frase de la papa, o "" si el producto trae los doce meses.

    Corta a proposito: va al pie de paneles que ya tienen otra nota obligatoria y el pie se
    recorta a tres lineas. El recorte de cobertura ya viaja ademas en el titulo del cuadro
    ("Papa (septiembre a diciembre)"), asi que aca alcanza con decir lo que el titulo no puede:
    que los meses que faltan no son meses en cero.
    """
    if not ctx.cobertura[producto]:
        return ""
    return ("La fuente entrega %s solo de %s: los meses que faltan no son ceros."
            % (pr.minuscula_inicial(ctx.etiqueta_producto[producto]), ctx.cobertura[producto]))


def tabla_bajo_el_grafico(ctx, declarado, anio, filas):
    """La tabla de datos que va DEBAJO de un grafico por año (maqueta "Agri 2", tercera vuelta).

    Las columnas son las MISMAS categorias del grafico (los años de la ventana) y cada fila
    trae su rotulo mas un valor ya formateado por columna. La columna del año elegido en la
    tira de periodo va marcada (`destacada`), que es el unico efecto que el selector tiene
    sobre un cuadro cuyo sujeto es la serie completa.

    `filas` es [(rotulo, [textos por año], es_total)]. Los numeros llegan formateados: este
    archivo no decide precision, la decide `ctx.texto` con la regla del spec de comunes.
    """
    columnas = [{"etiqueta": declarado["encabezado_primera_columna"], "num": False}]
    for a in ctx.anios:
        columnas.append({"etiqueta": str(a), "num": True,
                         "destacada": a == anio})
    return {
        "columnas": columnas,
        "filas": [{"celdas": [rotulo] + textos, "actual": total} for rotulo, textos, total in filas],
    }


def panel_combo_intensivos(ctx, spec, producto, anio, pie, geo=None, plantilla_titulo=None):
    """Barras de bultos declarados + linea de toneladas, por año, con dos ejes.

    Con `geo` dibuja el mismo cuadro recortado a un departamento de ORIGEN, que es lo que pide
    JC en sus observaciones de la hoja "Agri 2" para el popup "Mas informacion" (celda F73:
    "Graficos idem provincia por departamento x producto"). El titulo lo trae entonces el
    llamador, porque el de la maqueta nombra la provincia.

    Es el primer grafico de la maqueta "Agri 2" (chart9, ancla G9:AD23), titulo literal
    "Cebolla - Sgo del Estero - DTV Envios - Cant bolsas y tn por año": barras `clustered` de
    la serie "Bolsas" y linea de la serie "Tn", cinco categorias = los cinco años.

    La palabra "bolsas" NO es constante: la resuelve `composicion_de_bultos` contra el mart
    producto por producto. En cebolla da "bolsas" (99,6% Bolsas/Bolsitas); en batata (95,7%) y
    en papa (97,1%) da "bultos", y la nota al pie muestra la mezcla en los tres casos.
    """
    declarado = spec["paneles"]["combo"]
    rotulo, nota = composicion_de_bultos(ctx, producto, geo)
    titulo = titulo_literal(plantilla_titulo or declarado["titulo_protocolo"],
                            Producto=producto_con_recorte(ctx, producto),
                            Departamento=ctx.hechos.nombre[geo] if geo else "",
                            bultos=rotulo or "bultos")
    bultos = [ctx.hechos.total_bultos(producto, a, geo) for a in ctx.anios]
    toneladas = [dtv_valor(ctx, producto, a, "peso_tn", geo) for a in ctx.anios]
    if not [v for v in bultos if v] or not [v for v in toneladas if v]:
        return panel_vacio(titulo, "No hay declaraciones de este producto en la ventana de años.")
    eje_izq = ctx.eje(bultos, "bultos")
    eje_izq["nombre"] = pr.mayuscula_inicial(rotulo)
    eje_der = ctx.eje_secundario(toneladas, "tn", len(eje_izq["etiquetas"]) - 1)
    cobertura = nota_de_cobertura_mensual(ctx, producto)
    return {
        "titulo": titulo,
        "subtitulo": "",
        "pie": pie,
        "x": [str(a) for a in ctx.anios],
        "etiquetas": ["Año %d" % a for a in ctx.anios],
        # El año de la tira de periodo se DESTACA en el eje: los cinco años se dibujan siempre
        # (el sujeto del cuadro es la comparacion entre años) y sin esta marca el selector
        # quedaria mudo sobre este panel.
        "destacado": ctx.anios.index(anio) if anio in ctx.anios else None,
        "barras": {
            # El nombre de la serie sale del spec, con su concordancia ya resuelta
            # (rotulo_de_bultos.nombre_de_la_serie): nada de gramatica en el codigo.
            "nombre": ctx.rotulo_bultos["nombre_de_la_serie"][rotulo],
            "color": ctx.colores.solido("cantidad"),
            # Colores para cuando el zoom dibuja otro producto encima: el mismo tipo de
            # variable, otro paso de su rampa (`Colores.comparacion`).
            "color_comp": ctx.colores.comparacion("cantidad"),
            "puntos": bultos,
            "textos": ["%s %s" % (ctx.texto(v), rotulo) if v is not None else "S/D"
                       for v in bultos],
        },
        "linea": {
            "nombre": DTV_ETIQUETA["peso_tn"],
            "color": ctx.colores.solido("peso_tn"),
            "color_comp": ctx.colores.comparacion("peso_tn"),
            "puntos": toneladas,
            "textos": [ctx.con_unidad(v, "peso_tn") for v in toneladas],
        },
        "eje": eje_izq,
        "eje2": eje_der,
        # La tabla de datos bajo el grafico (Imagen 109 de la hoja): dos filas, los bultos y
        # las toneladas, con los mismos cinco años como columnas. El rotulo de la primera fila
        # lo decide la composicion, igual que el eje: "Bolsas" en cebolla, "Bultos" en el resto.
        "tabla": tabla_bajo_el_grafico(ctx, declarado["tabla"], anio, filas_tabla_combo(
            ctx, declarado, rotulo, bultos, toneladas, "")),
        # La MISMA tabla con cada fila rotulada con su producto ("Cebolla · Bolsas"). Es la que
        # se dibuja cuando el zoom compara dos productos: dos bloques con los mismos rotulos no
        # se podrian distinguir. Se compone aca, como todo texto del sitio.
        "tabla_comp": tabla_bajo_el_grafico(ctx, declarado["tabla"], anio, filas_tabla_combo(
            ctx, declarado, rotulo, bultos, toneladas, ctx.etiqueta_producto[producto])),
        "nota": (nota + " " + cobertura).strip(),
    }


def filas_tabla_combo(ctx, declarado, rotulo, bultos, toneladas, sujeto):
    """Las dos filas de la tabla del cuadro combinado: los bultos y las toneladas.

    Con `sujeto` los rotulos quedan rotulados con el producto, que es lo que hace falta cuando
    hay dos tablas una debajo de la otra (comparacion del zoom). La plantilla del prefijo sale
    del spec (`tabla.rotulo_comparado`), como todo texto.
    """
    def rotular(texto_fila):
        if not sujeto:
            return texto_fila
        return titulo_literal(declarado["tabla"]["rotulo_comparado"],
                              Producto=sujeto, Fila=texto_fila)
    return [
        (rotular(titulo_literal(declarado["tabla"]["filas"][0]["rotulo"],
                                Bultos=pr.mayuscula_inicial(rotulo))),
         [ctx.texto(v) if v is not None else "S/D" for v in bultos], False),
        (rotular(declarado["tabla"]["filas"][1]["rotulo"]),
         [ctx.texto(v, "peso_tn") if v is not None else "S/D" for v in toneladas], False),
    ]


def panel_apiladas_intensivos(ctx, spec, producto, anio, pie):
    """Toneladas por departamento de ORIGEN, apiladas, un bloque por año.

    Segundo grafico de la maqueta (chart10, ancla G27:AD42): barras `stacked`, siete series
    para la cebolla (una por departamento) y las mismas cinco categorias de años.

    Entran TODOS los departamentos con movimiento, sin "Resto": son pocos por definicion
    (7 / 6 / 4 de 27) y el grafico de JC tampoco agrupa ninguno. El alto de cada pila es el
    total provincial de ese año, que es lo que el mapa mostraba antes.
    """
    declarado = spec["paneles"]["apiladas"]
    titulo = titulo_literal(declarado["titulo_protocolo"],
                            Producto=producto_con_recorte(ctx, producto))
    totales = []
    for geo in ctx.hechos.deptos:
        puntos = [dtv_valor(ctx, producto, a, declarado["medida"], geo) for a in ctx.anios]
        suma = sum(v for v in puntos if v is not None)
        if suma:
            totales.append((suma, geo, puntos))
    if not totales:
        return panel_vacio(titulo, "No hay movimientos de este producto en la ventana de años.")
    # De mayor a menor: el departamento que mas pesa queda en la BASE de la pila y las lonjas
    # finas arriba, que es donde se las ve. El desempate por nombre deja el orden deterministico.
    totales.sort(key=lambda t: (-t[0], pr.clave_alfabetica(ctx.hechos.nombre[t[1]])))
    series = []
    for _, geo, puntos in totales:
        nombre = ctx.hechos.nombre[geo]
        series.append({
            "nombre": nombre,
            # El color lo fija el NOMBRE del departamento y se asigna una sola vez para toda la
            # familia (ctx.color_depto): asi ROBLES es del mismo color en cebolla, batata y
            # papa, aunque cambie de puesto en la pila.
            "color": ctx.color_depto[nombre],
            "puntos": [v if v is not None else 0.0 for v in puntos],
            "textos": [ctx.con_unidad(v, declarado["medida"]) for v in puntos],
        })
    alturas = [sum(s["puntos"][i] for s in series) for i in range(len(ctx.anios))]
    con_dato = ctx.hechos.deptos_con_movimiento(producto)
    nota = ("%d de los %d departamentos de la provincia %s DTV de %s en estos años. Los que no "
            "aparecen no son ceros: no tienen ninguna declaración de tránsito de este producto."
            % (len(con_dato), len(ctx.hechos.deptos),
               "tiene" if len(con_dato) == 1 else "tienen",
               pr.minuscula_inicial(ctx.etiqueta_producto[producto])))
    cobertura = nota_de_cobertura_mensual(ctx, producto)
    return {
        "titulo": titulo,
        "subtitulo": ctx.subtitulo_unidad(DTV_UNIDAD[declarado["medida"]]),
        "pie": pie,
        "x": [str(a) for a in ctx.anios],
        "etiquetas": ["Año %d" % a for a in ctx.anios],
        "destacado": ctx.anios.index(anio) if anio in ctx.anios else None,
        "series": series,
        "totales": [ctx.con_unidad(v, declarado["medida"]) for v in alturas],
        "eje": ctx.eje(alturas, DTV_UNIDAD[declarado["medida"]]),
        # La tabla de datos bajo el grafico (Imagen 111 de la hoja): una fila por departamento
        # de origen y una columna por año, en toneladas. ALFABETICA, que es como la dibuja JC
        # y como se busca una fila en una tabla; el grafico de arriba apila de mayor a menor
        # porque ahi el orden tiene un motivo visual (la base de la pila es el que mas pesa).
        # El total provincial va PRIMERO y marcado (protocolo, tablas.estructura).
        "tabla": tabla_bajo_el_grafico(ctx, declarado["tabla"], anio, (
            [("Total provincia",
              [ctx.texto(v, declarado["medida"]) for v in alturas], True)]
            + [(ctx.hechos.nombre[geo],
                [ctx.texto(v if v is not None else 0.0, declarado["medida"]) for v in puntos],
                False)
               for _, geo, puntos in sorted(
                   totales, key=lambda t: pr.clave_alfabetica(ctx.hechos.nombre[t[1]]))]
        )),
        "nota": (nota + " " + cobertura).strip(),
    }


def panel_tabla_superficie(ctx, spec, producto, anio, pie):
    """"Estimaciones de superficies cosechadas (*)": el cuarto panel de la maqueta.

    No tiene grafico (celda AM35 de la hoja, con las dos notas de JC en AF36 y AF37): es la
    tabla que JC dibujo en la Imagen 122 (ancla AG40:BE52), DEPARTAMENTOS POR AÑO en
    hectareas, con fila TOTAL. Va por departamento porque es lo que la propia maqueta aclara
    al lado del calculo ("Para provincia y departamentos", celda AO65) y porque ese es el
    lugar donde JC quiere su mapa de calor cuando entre (celda F72): el dia que llegue,
    reemplaza a estas filas sin mover nada mas.

    Las toneladas ya no van al lado: la tabla del cuadro de apiladas muestra exactamente esas
    toneladas por departamento y por año, que son el numerador de esta cuenta. El calculo
    sigue a la vista y auditable, una sola vez y en el cuadro que le corresponde.
    """
    declarado = spec["paneles"]["tabla-superficie"]
    titulo = titulo_literal(declarado["titulo_protocolo"],
                            Producto=producto_con_recorte(ctx, producto))
    medida = SUPERFICIE_ESTIMADA
    # Una fila por departamento con DTV en ALGUN año de la ventana; dentro de la fila, el año
    # sin declaraciones va en CERO, como en la maqueta. La regla "un departamento sin DTV no
    # se dibuja como cero" es sobre la FILA, no sobre la celda.
    filas = []
    for geo in ctx.hechos.deptos:
        puntos = [dtv_valor(ctx, producto, a, medida, geo) for a in ctx.anios]
        if not [v for v in puntos if v]:
            continue
        filas.append((ctx.hechos.nombre[geo], puntos))
    if not filas:
        return panel_vacio(titulo, "No hay DTV de este producto en la ventana de años.")
    filas.sort(key=lambda f: pr.clave_alfabetica(f[0]))
    totales = [dtv_valor(ctx, producto, a, medida) for a in ctx.anios]
    # El total provincial va PRIMERO y marcado, como manda el protocolo
    # (_protocolo-presentacion.tablas.estructura.total_arriba). El rotulo es el de la maqueta.
    cuerpo = [(declarado["rotulo_del_total"],
               [ctx.texto(v if v is not None else 0.0, medida) for v in totales], True)]
    for nombre, puntos in filas:
        cuerpo.append((nombre,
                       [ctx.texto(v if v is not None else 0.0, medida) for v in puntos],
                       False))
    nota = ctx.aclaracion_superficie
    cobertura = nota_de_cobertura_mensual(ctx, producto)
    if cobertura:
        nota = cobertura + " " + nota
    return {
        "titulo": titulo,
        "subtitulo": ctx.subtitulo_unidad(DTV_UNIDAD[medida]),
        "pie": pie,
        "tabla": tabla_bajo_el_grafico(ctx, declarado, anio, cuerpo),
        "nota": nota,
    }


# --------------------------------------------------------------------------
# precios-mcba: el cuarto grafico de la maqueta "Agri 2" (chart8), base 8
# --------------------------------------------------------------------------
# Es el unico panel del sitio que NO viaja en las combinaciones del tablero. Motivo: sus
# filtros son SUYOS -grupo, especie, cuatro dimensiones de producto, modo y rango- y no tienen
# nada que ver con el producto y el año que gobiernan los otros tres cuadros. Meterlos en la
# clave de la combinacion multiplicaria las 15 combinaciones del tablero por varios cientos y
# el navegador bajaria todo eso para dibujar una sola linea.
#
# COMO SE ACOTA EL PAYLOAD (el riesgo real: seis dimensiones por 101 meses)
# Cuatro decisiones, en orden de cuanto ahorran:
#
#   1. No se genera el producto cartesiano. Las combinaciones que EXISTEN en el mart son 67
#      (contra varios miles posibles). El reticulado de selecciones -cada dimension en "Todas"
#      o en uno de sus valores- da 650 selecciones sobre esas 67 combinaciones.
#   2. Las 650 selecciones caen sobre 159 series distintas: cuando una dimension tiene un solo
#      valor, elegirlo o dejar "Todas" seleccionan lo mismo. Se guarda la serie una vez y un
#      mapa `claves` de seleccion a serie.
#   3. El JSON se parte POR ESPECIE y POR MODO (el mismo patron con que el mapa de cultivos
#      parte sus 600 combinaciones). La pagina baja un archivo: el de la especie que se esta
#      mirando, en el modo que se esta mirando. La serie diaria pesa quince veces mas que la
#      mensual y el modo por defecto es el mensual, asi que casi nunca se baja.
#   4. Todo lo que se repite entre series del mismo archivo sale a una tabla del archivo: las
#      escalas del eje vertical y los rotulos de mes. Una escala se usa en decenas de series.
TODAS = "*"          # el valor del desplegable "Todas". No colisiona con `Precios.SIN_DATO`
                     # (""), que es la opcion "Sin dato": son dos cosas distintas y el JSON
                     # tiene que poder distinguirlas.
MODOS = ("mensual", "diario")


def capitalizar_valor(valor):
    """"CHANTENAY" -> "Chantenay", "ANC.COKENA" -> "Anc.cokena", "008/012" -> "008/012".

    Inicial mayuscula por palabra y el resto en minuscula. Es como escribe JC los valores de
    estos cuatro desplegables en su maqueta ("Chantennay", "Bolsa", "Primera", "Todas") y es
    mecanico: no hay tabla de nombres porque ponerle nombre propio a decenas de abreviaturas
    de la fuente seria interpretarla (la misma regla con la que los departamentos se muestran
    tal como los manda dim_geo).
    """
    return " ".join(p[:1].upper() + p[1:].lower() for p in str(valor).split(" "))


def etiqueta_de_dimension(etiquetas, valor):
    """El texto de una opcion de los cuatro desplegables, incluidos los dos casos especiales.

    `TODAS` y el valor vacio (la dimension que la fuente NO declara) son opciones de verdad y
    llevan el rotulo que declara el spec. Sin la segunda, las cinco especies sin variedad
    -REMOLACHA, PEREJIL, SANDIA, ACELGA y TUNA- desaparecerian al primer filtro.
    """
    if valor == TODAS:
        return etiquetas["rotulo_todas"]
    if valor == pc.Precios.SIN_DATO:
        return etiquetas["rotulo_sin_dato"]
    return capitalizar_valor(valor)


def precio_texto(valor):
    """"415,08 $/kg". Dos decimales siempre: los precios van de 3,79 a 4.500 y el centavo es
    informacion en la punta baja de la serie."""
    return "%s $/kg" % pr.fmt_numero(valor, 2)


class TablaDeEscalas:
    """Las escalas del eje vertical de un archivo, sin repetir ninguna.

    El eje arranca en CERO, como en el resto del sitio, asi que su unica variable es el maximo
    del tramo VISIBLE. Se guarda una escala por cada tope posible y cada serie se queda con los
    indices de las suyas; el navegador elige despues la primera que cubre lo que se ve, sin
    componer un solo numero (los rotulos de cada marca vienen resueltos de aca).

    Es lo que hace que al achicar el rango la escala se ajuste y se vean las variaciones
    (_protocolo-presentacion.formato_v1.cuarta_tanda.escala_legible): con una escala fija de 0
    a 4.500, los primeros años de cualquier serie quedarian pegados al piso.
    """

    def __init__(self):
        self.escalas = []
        self._indice = {}

    def indices_para(self, valores):
        """Los indices de las escalas que esta serie puede llegar a necesitar, de menor a mayor
        tope. Una por cada valor de la serie, deduplicadas: cualquier tramo tiene como maximo
        uno de esos valores."""
        firmas = []
        for tope in sorted(set(valores)):
            marcas = pr.marcas_eje(0.0, tope)
            firma = (marcas["min"], marcas["max"], marcas["paso"])
            if firma in firmas:
                continue
            firmas.append(firma)
            if firma not in self._indice:
                enteras = all(float(m).is_integer() for m in marcas["marcas"])
                self._indice[firma] = len(self.escalas)
                self.escalas.append({
                    "min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
                    "etiquetas": {clave_js(m): pr.fmt_numero(m, 0 if enteras else 2)
                                  for m in marcas["marcas"]},
                    "minimo": minimo_rotuladas(),
                })
        firmas.sort(key=lambda f: f[1])
        return [self._indice[f] for f in firmas]


def marcas_del_eje_horizontal(periodos):
    """Meses agrupados por año, como el eje del grafico de JC.

    Devuelve (marcas, cortes):
      marcas  [[indice, "Jul", "2017"], ...] una por MES -no una por punto-, con el año
              siempre escrito. En la serie mensual hay una marca por punto; en la diaria, una
              por mes (un punto por dia daria miles de marcas).
      cortes  los indices de marca donde empieza un año nuevo. Es la guia vertical que separa
              los grupos, y ademas le dice al navegador en que marcas escribir el año: en esas
              y en la primera que se vea.

    Cuales de esas marcas entran finalmente en el eje lo decide el navegador segun el ancho,
    pero los TEXTOS salen todos de aca.
    """
    marcas, cortes = [], []
    ultimo = None
    for i, periodo in enumerate(periodos):
        clave = periodo[:7]
        if clave == ultimo:
            continue
        if ultimo is None or clave[:4] != ultimo[:4]:
            cortes.append(len(marcas))
        marcas.append([i, veg.MESES_CORTOS[int(clave[5:7]) - 1], clave[:4]])
        ultimo = clave
    return marcas, cortes


def frase_de_cobertura(periodos):
    """"Cotiza 44 meses, entre julio de 2017 y diciembre de 2025."

    Sale del mart y no de un texto fijo: es la prueba de la regla 3 de JC ("rangos solo donde
    aparece la especie"), o sea que la serie no tiene huecos porque los meses sin dato no se
    dibujan ni se ofrecen en el rango. Sin esta frase, un lector podria leer 44 puntos
    seguidos como 44 meses consecutivos.
    """
    def largo(periodo):
        return "%s de %s" % (veg.MESES[int(periodo[5:7]) - 1], periodo[:4])
    frase = "Esta selección cotiza %s %s" % (pr.fmt_numero(len(periodos), 0),
                                             "mes" if len(periodos) == 1 else "meses")
    if len(periodos) > 1:
        frase += ", entre %s y %s" % (largo(periodos[0]), largo(periodos[-1]))
    return frase + "."


def puntos_mensuales(precios, especie, combos):
    """[(periodo, valor, texto)] con un punto por mes con dato, y solo esos (regla 3 de JC).

    Cada punto es el PROMEDIO SIMPLE de los promedios diarios del mes: es lo unico que el mart
    habilita (`agregable: false`, `agregacion: promedio`, `ponderacion: sin ponderar`). El
    tooltip dice sobre cuantos dias se promedio, que es la parte que no se puede esconder.
    """
    salida = []
    for periodo, precio, cotizaciones, dias in precios.serie_mensual(especie, combos):
        detalle = "%s %s con cotización" % (pr.fmt_numero(dias, 0),
                                            "día" if dias == 1 else "días")
        if cotizaciones != dias:
            detalle += " (%s cotizaciones)" % pr.fmt_numero(cotizaciones, 0)
        texto = "%s de %s · %s · promedio de %s" % (
            veg.MESES[int(periodo[5:7]) - 1].capitalize(), periodo[:4],
            precio_texto(precio), detalle)
        salida.append((periodo, precio, texto))
    return salida


def puntos_diarios(precios, especie, combos):
    """[(fecha, valor, texto)] con un punto por dia con cotizacion.

    El rango se sigue eligiendo POR MES ("Mes" y "Año", como lo dibuja JC), asi que el id de
    cada punto es su fecha y el recorte se hace contra el mes que la fecha contiene.
    """
    salida = []
    for fecha, precio, cotizaciones in precios.serie_diaria(especie, combos):
        texto = "%s/%s/%s · %s" % (fecha[8:], fecha[5:7], fecha[:4], precio_texto(precio))
        if cotizaciones > 1:
            texto += " · promedio de %s cotizaciones del día" % pr.fmt_numero(cotizaciones, 0)
        salida.append((fecha, precio, texto))
    return salida


def serie_de_precios(declarado, puntos, modo, escalas, titulo):
    """Un bloque de serie listo para dibujar: valores, textos, marcas del eje y su nota al pie.

    `meses` e `inicios` son el mecanismo del rango: `meses` son los unicos meses elegibles -los
    que tienen dato, que es la regla 3 de JC- e `inicios[k]` es el indice del primer punto del
    mes k. Recortar de "Jul 2017" a "Oct 2018" es quedarse con los puntos entre `inicios` de
    uno y el final del otro; no hace falta mirar ninguna fecha.
    """
    if not puntos:
        return None
    ids = [p[0] for p in puntos]
    valores = [p[1] for p in puntos]
    marcas, cortes = marcas_del_eje_horizontal(ids)
    meses, inicios = [], []
    for i, identificador in enumerate(ids):
        if not meses or meses[-1] != identificador[:7]:
            meses.append(identificador[:7])
            inicios.append(i)
    notas = [limpiar(declarado["notas_al_pie"][modo]),
             limpiar(declarado["notas_al_pie"]["corrientes"]),
             frase_de_cobertura(meses)]
    return {
        "titulo": titulo,
        "valores": valores,
        "textos": [p[2] for p in puntos],
        "marcas": marcas,
        "cortes": cortes,
        "meses": meses,
        "inicios": inicios,
        "escalas": escalas.indices_para(valores),
        "nota": " ".join(notas),
    }


def titulo_de_precios(declarado, especie, combos):
    """"Zanahoria Chantenay - Precio promedio en MCBA, origen Sgo del Estero - $/kg (corrientes)".

    El slot {Producto} es la especie mas la variedad, y la variedad sale del DATO: JC escribe
    "Chantennay" con dos enes y el mart dice "CHANTENAY". Un titulo no puede nombrar algo
    distinto de lo que el grafico muestra.

    La variedad entra SOLO si la seleccion deja una sola variedad no vacia. Con "Todas" sobre
    dos variedades el titulo seria mentira, y en las especies donde la fuente no declara
    variedad (la sandia) no hay nada que agregar.
    """
    variedades = {combo[0] for combo in combos}
    etiqueta = declarado["etiquetas"]["especies"][especie]
    if len(variedades) == 1:
        unica = next(iter(variedades))
        if unica != pc.Precios.SIN_DATO:
            etiqueta = "%s %s" % (etiqueta, capitalizar_valor(unica))
    return titulo_literal(declarado["grafico"]["titulo_protocolo"], Producto=etiqueta)


def seleccion_por_defecto(declarado, opciones, claves):
    """Con que valores arranca cada desplegable en esta especie.

    Los de la maqueta de JC si la especie los tiene, "Todas" si no. Si aun asi la combinacion
    no existe, se afloja de derecha a izquierda hasta que exista: ninguna seleccion por defecto
    puede dejar el cuadro vacio.
    """
    defecto = []
    for selector in declarado["selectores_propios"]:
        pedido = selector["defecto"]
        defecto.append(pedido if pedido in opciones[selector["id"]] else TODAS)
    for i in range(len(defecto), -1, -1):
        clave = "|".join(defecto[:i] + [TODAS] * (len(defecto) - i))
        if clave in claves:
            return clave.split("|")
    raise pr.ErrorDeProtocolo(
        "El panel de precios no encuentra ninguna seleccion con datos (%s)" % defecto)


def archivos_de_especie(declarado, precios, especie):
    """Los dos JSON de una especie: {"mensual": ..., "diario": ...}.

    `claves` mapea cada seleccion posible ("CHANTENAY|BOLSA|Primera|*") a la serie que le
    corresponde. Dos selecciones comparten serie cuando seleccionan las mismas combinaciones,
    que es lo que pasa siempre que una dimension tiene un solo valor.

    `combos` viaja tal cual para que el navegador pueda ENCADENAR los desplegables sin
    recalcular nada: las opciones validas de una dimension son los valores que aparecen en las
    combinaciones que cumplen lo ya elegido. Es lo que evita las pantallas vacias.
    """
    combos = precios.combos[especie]
    opciones = precios.opciones[especie]
    for dim, valores in opciones.items():
        for valor in valores:
            if "|" in valor:
                raise pr.ErrorDeProtocolo(
                    "El mart de precios trae el valor %r en la dimension %s y la clave de "
                    "seleccion usa '|' como separador" % (valor, dim))

    puntos_de = {"mensual": puntos_mensuales, "diario": puntos_diarios}
    escalas = {modo: TablaDeEscalas() for modo in MODOS}
    series = {modo: {} for modo in MODOS}
    claves, por_firma = {}, {}
    for seleccion in itertools.product(*[[None] + opciones[d] for d in pc.DIMENSIONES]):
        elegidos = precios.combos_que_cumplen(especie, seleccion)
        if not elegidos:
            continue
        firma = tuple(elegidos)
        if firma not in por_firma:
            por_firma[firma] = "s%d" % len(por_firma)
            titulo = titulo_de_precios(declarado, especie, elegidos)
            for modo in MODOS:
                series[modo][por_firma[firma]] = serie_de_precios(
                    declarado, puntos_de[modo](precios, especie, elegidos), modo,
                    escalas[modo], titulo)
        claves["|".join(TODAS if v is None else v for v in seleccion)] = por_firma[firma]

    defecto = seleccion_por_defecto(declarado, opciones, claves)
    # Rotulos de mes del archivo: los comparten todas sus series y son los que se leen en los
    # dos desplegables del rango.
    meses = sorted({mes for modo in MODOS for serie in series[modo].values()
                    if serie for mes in serie["meses"]})
    rotulos = {mes: "%s %s" % (veg.MESES_CORTOS[int(mes[5:7]) - 1], mes[:4]) for mes in meses}

    comun = {
        "especie": especie,
        "etiqueta": declarado["etiquetas"]["especies"][especie],
        "dimensiones": {
            d: [{"v": TODAS, "t": etiqueta_de_dimension(declarado["etiquetas"], TODAS)}]
               + [{"v": v, "t": etiqueta_de_dimension(declarado["etiquetas"], v)}
                  for v in opciones[d]]
            for d in pc.DIMENSIONES
        },
        "combos": [list(c) for c in combos],
        "defecto": defecto,
        "claves": claves,
        "rotulos_mes": rotulos,
    }
    return {modo: dict(comun, modo=modo, escalas=escalas[modo].escalas,
                       series=series[modo])
            for modo in MODOS}


def construir_precios_mcba(ctx, spec):
    """El panel de precios del MCBA: lo que va en el JSON de la pagina y sus archivos de datos.

    Devuelve {"pagina": ..., "archivos": [...]}. Los archivos se escriben en `escribir_sitio`,
    que es quien tiene el escritor, y ahi cada chip recibe las rutas de los suyos.
    """
    declarado = spec["paneles"]["precios-mcba"]
    precios = ctx.precios

    reales = sorted(precios.fuentes)
    esperado = declarado["organismo_esperado"]
    if reales != [esperado]:
        raise pr.ErrorDeProtocolo(
            "El panel de precios espera fuente %r y el mart trae %r" % (esperado, reales))

    # Los grupos son los del spec (las dos sub-pestañas que dibuja JC) y tienen que ser los del
    # mart: si la fuente manda un grupo nuevo, el build corta con su nombre en vez de
    # esconderlo detras de una pestaña que no existe.
    declarados = [p["id"] for p in declarado["sub_pestanias"]]
    sobran = [g for g in precios.grupos if g not in declarados]
    if sobran:
        raise pr.ErrorDeProtocolo(
            "El mart de precios trae los grupos %s y el spec solo declara sub-pestañas para %s"
            % (", ".join(sobran), ", ".join(declarados)))

    chips, archivos, pestanias = [], [], []
    for pestania in declarado["sub_pestanias"]:
        especies = precios.especies(pestania["id"])
        if not especies:
            raise pr.ErrorDeProtocolo(
                "La sub-pestaña %s del panel de precios no tiene ninguna especie con "
                "cotizacion en el mart" % pestania["id"])
        for especie in especies:
            if especie not in declarado["etiquetas"]["especies"]:
                raise pr.ErrorDeProtocolo(
                    "El mart de precios trae la especie %r y el spec no le declara etiqueta "
                    "(paneles.precios-mcba.etiquetas.especies)" % especie)
            chips.append({"v": especie, "t": declarado["etiquetas"]["especies"][especie],
                          "grupo": pestania["id"], "i": len(archivos)})
            archivos.append(archivos_de_especie(declarado, precios, especie))
        # El chip que arranca elegido en cada pestaña: el de JC (la zanahoria) en la que el la
        # dibujo, y en la otra -la de frutas, que JC no dibujo- la especie con MAS
        # cotizaciones. El criterio alfabetico abria en LIMON, que tiene una sola cotizacion
        # en todo el periodo: el cuadro arrancaba con un grafico de un punto.
        defecto = declarado["chips_cultivo"]["defecto"]
        pestanias.append({
            "id": pestania["id"], "etiqueta": pestania["etiqueta"],
            "actual": bool(pestania.get("defecto")),
            "especie": (defecto if defecto in especies
                        else max(especies, key=lambda e: (precios.cotizaciones(e),
                                                          pr.clave_alfabetica(e)))),
        })

    # Los nueve chips que JC dibujo tienen que seguir existiendo en el dato. Es una AUDITORIA,
    # no un universo: el universo sale del mart (chips_cultivo.por_que_salen_del_mart).
    faltan = sorted(set(declarado["chips_cultivo"]["dibujados_por_jc"])
                    - {chip["t"] for chip in chips})
    if faltan:
        raise pr.ErrorDeProtocolo(
            "El panel de precios: JC dibujo chips para %s y el mart no trae esas especies"
            % ", ".join(faltan))

    pagina = {
        "familia": declarado["rotulo_de_familia"],
        "pestanias": pestanias,
        "chips": chips,
        "dimensiones": [{"id": s["id"], "rotulo": s["rotulo"]}
                        for s in declarado["selectores_propios"]],
        "modo": {
            "rotulo": declarado["modo"]["rotulo"],
            "opciones": [{"v": o["id"], "t": o["etiqueta"]}
                         for o in declarado["modo"]["opciones"]],
            "defecto": next(o["id"] for o in declarado["modo"]["opciones"]
                            if o.get("defecto")),
        },
        "rango": {"inicio": declarado["rango"]["inicio"]["rotulo"],
                  "fin": declarado["rango"]["fin"]["rotulo"]},
        # El subtitulo lleva la unidad (obligatoria, protocolo) y el tramo que se esta viendo
        # (formato_v1.parametros_explicitos). Los dos slots que quedan son rotulos de mes que
        # el propio build compuso (`rotulos_mes`): el navegador los sustituye, no los arma.
        "subtitulo": declarado["grafico"]["subtitulo_protocolo"].replace(
            "{unidad_larga}", pr.unidad_larga(ctx.protocolo, declarado["grafico"]["unidad"])),
        "color": ctx.colores.solido(declarado["grafico"]["medida"]),
        # La cita de fuente NO es la del tablero (SENASA): este cuadro tiene la suya, que es la
        # que JC escribe en la celda AE31 con el organismo desplegado (backlog 14). El
        # organismo del mart ya se verifico mas arriba contra `organismo_esperado`.
        "pie": declarado["fuente_al_pie"],
    }
    return {"pagina": pagina, "archivos": archivos}


# --------------------------------------------------------------------------
# El popup "Mas informacion" de cultivos intensivos (hoja "Agri 2", OBSERVACIONES)
# --------------------------------------------------------------------------
# JC lo define en dos bloques de su hoja, y les dibuja un boton "Más información" a cada
# columna de la maqueta (celdas H54 y AX54):
#
#   "Más información   EN DTV:"                                             (celda E71)
#     > Mapas calor por departamento por producto por volumen               (F72)
#     > Graficos idem provincia por departamento x producto                 (F73)
#     > Informes por tipo de movimiento (*) por producto provincia y por
#       departamento (sin busqueda, solo resumenes totales anuales)         (F74)
#     > Informes por provincia de destino, ... (idem)                       (F76)
#     > Mapas calor pais con provincias de destino por producto             (F77)
#
#   "Más información   EN ESTIMACIONES SUPERFICIES"                         (celda E79)
#     > A la tabla, solo agregarle mapa de calor (que en resumen sera identico al de
#       volumen porque tiene valores constantes) por producto               (F80)
#
# QUE NO SE CONSTRUYE Y POR QUE: los dos de PROVINCIA DE DESTINO (F76 y F77). Son dato de
# contraparte interprovincial y la regla de CLAUDE.md no los deja salir a lo publico sin
# decision de Francisco; el precedente de la base 85 dejo dos vistas equivalentes en
# `_privado`. Francisco decidio el 2-oct-2026 dejarlos afuera por ahora. Siguen anotados en
# _comunes-dtv-hortalizas.fuera_de_alcance, que es donde ya estaban.
#
# NINGUNO de estos cuadros filtra por año: suman la ventana entera, igual que los cuadros del
# tablero (el spec explica por que en `selectores.anio.que_controla`).
def _info_dtv_mapa(ctx, spec, producto, medida, pie):
    """Un mapa de calor de los departamentos de ORIGEN, por volumen o por superficie estimada.

    Es el F72 de JC y, con la otra medida, su F80. El propio JC anticipa que los dos van a
    dibujar la misma mancha ("en resumen sera identico al de volumen porque tiene valores
    constantes"): la superficie estimada son los kilos de las DTV sobre un rendimiento fijo por
    producto, o sea el mapa de volumen multiplicado por una constante. Se emiten igual los dos,
    porque son dos bloques distintos de su lista y cada uno habla en su unidad.
    """
    declarado = spec["paneles"]["mas-informacion"]["mapas"]
    hechos = ctx.hechos
    nombres_mapa = dict(hechos.nombre)
    for geo_id, nombre in nombres_extra_geojson().items():
        nombres_mapa.setdefault(geo_id, nombre)
    deptos, con_dato = [], []
    for geo in sorted(nombres_mapa_solo_deptos(nombres_mapa)):
        valores = [dtv_valor(ctx, producto, anio, medida, geo) for anio in ctx.anios]
        limpios = [v for v in valores if v is not None]
        valor = sum(limpios) if limpios else None
        deptos.append({
            "id": geo, "nombre": nombres_mapa[geo], "v": valor,
            # El mouseover muestra el nombre y el detalle por año, nunca el geo_id.
            "filas": [[str(anio), ctx.con_unidad(v, medida)]
                      for anio, v in zip(ctx.anios, valores) if v is not None],
        })
        if valor is not None:
            con_dato.append(valor)
    if not con_dato:
        return panel_vacio("", limpiar(declarado["sin_datos"]))
    escala = pr.quintiles(con_dato)
    # La rampa es la del TIPO DE VARIABLE, como en todos los mapas de calor del sitio, y el
    # tipo lo declara la propia familia (_comunes-dtv-hortalizas.presentacion.tipos_de_variable:
    # `peso_tn` es produccion -ocre- y `superficie_estimada_ha` es superficie -verde-). Son las
    # tres rampas que dibujo JC en su hoja "Agri 1"; aca no se elige ninguna a mano.
    rampa = ctx.colores.rampa(medida)
    for fila in deptos:
        if fila["v"] is None:
            fila["color"] = ctx.colores.sin_dato
        else:
            fila["color"] = rampa[min(pr.clase_de(fila["v"], escala["cortes"]), len(rampa)) - 1]
        fila["t"] = ctx.texto(fila["v"], medida)
    total = sum(v for v in (dtv_valor(ctx, producto, anio, medida) for anio in ctx.anios)
                if v is not None)
    return {
        "titulo": titulo_literal(declarado["titulo"][medida],
                                 Producto=producto_con_recorte(ctx, producto),
                                 desde=str(ctx.anios[0]), hasta=str(ctx.anios[-1])),
        "subtitulo": ctx.subtitulo_unidad(DTV_UNIDAD[medida]),
        "pie": pie,
        "nota": nota_de_cobertura_mensual(ctx, producto),
        "geojson": GEOJSON,
        "accion": "",
        "rotulos": bool(declarado.get("rotulos_departamento")),
        "accion_con_departamento": None,
        # NI selecciona NI navega: el popup es estatico. Sin esto el mapa engancharia el clic y
        # la manito prometeria adentro del dialogo algo que no existe.
        "selecciona": False,
        "ficha": None,
        "aspecto": aspecto_mapa(), "relacion": relacion_mapa(),
        "deptos": deptos,
        "unidad": DTV_UNIDAD[medida],
        "escala": escala_del_panel_mapa(ctx, deptos, escala, rampa, DTV_UNIDAD[medida]),
        "total": "%s: %s %s" % (declarado["rotulo_total"], ctx.texto(total, medida),
                                DTV_UNIDAD[medida]),
    }


def _info_dtv_por_departamento(ctx, spec, producto, pie):
    """El F73 de JC: "Graficos idem provincia por departamento x producto".

    El cuadro de la provincia es el combo de la maqueta (bultos en barras, toneladas en linea,
    un año por categoria). Aca va el MISMO cuadro -el mismo constructor, no una copia- uno por
    departamento de origen con movimiento. Son pocos por definicion (8 en toda la familia):
    solo hay DTV donde hubo movimiento registrado.
    """
    declarado = spec["paneles"]["mas-informacion"]["por_departamento"]
    # El corto, porque estos cuadros van en grilla: el largo repite siete veces lo que ya
    # dicen el titulo del popup y el de la seccion. El largo sigue declarado por si algun dia
    # vuelven a ir apilados.
    plantilla = declarado.get("titulo_en_grilla") or declarado["titulo"]

    def volumen(geo):
        return sum(v for v in (dtv_valor(ctx, producto, a, "peso_tn", geo) for a in ctx.anios)
                   if v is not None)

    # De MAYOR a MENOR volumen movido, no alfabetico. Son siete cuadros iguales y van en una
    # grilla: el orden es lo unico que le dice al lector por donde empezar, y con cada cuadro
    # en su propia escala el alfabetico ponia primero al que menos mueve. Es el mismo criterio
    # que ya usan los rankings y la tabla por tipo de movimiento.
    salida = []
    for geo in sorted(ctx.hechos.deptos_con_movimiento(producto),
                      key=lambda g: (-volumen(g), pr.clave_alfabetica(ctx.hechos.nombre[g]))):
        panel = panel_combo_intensivos(ctx, spec, producto, None, pie, geo, plantilla)
        if panel.get("vacio"):
            continue
        salida.append({"id": "dto-" + geo, "forma": "combo", "panel": panel})
    return salida


def _info_dtv_tipos_de_movimiento(ctx, spec, producto, pie):
    """El F74 de JC: "Informes por tipo de movimiento (*) por producto provincia y por
    departamento (sin busqueda, solo resumenes totales anuales)".

    Dos tablas, que es lo que pide: la provincial (tipo x año) y la departamental, que suma el
    departamento de origen como primera columna. SIN buscador y sin mas grano que el año: son
    resumenes, no un explorador de las DTV.
    """
    declarado = spec["paneles"]["mas-informacion"]["tipos_de_movimiento"]
    tipos = ctx.hechos.movimientos_con_dato(producto)
    if not tipos:
        return []
    anios = ctx.anios
    columnas_anios = [{"etiqueta": str(a), "num": True} for a in anios]

    def celdas(iniciales, valores):
        return {"celdas": list(iniciales) + [ctx.texto(v, "peso_tn") if v is not None else "S/D"
                                             for v in valores]}

    filas = []
    for tipo in tipos:
        valores = [ctx.hechos.total_movimiento(producto, a, tipo, "peso_tn") for a in anios]
        total = sum(v for v in valores if v is not None)
        filas.append((-total, pr.clave_alfabetica(tipo), celdas([tipo], valores)))
    filas.sort(key=lambda t: (t[0], t[1]))
    salida = [{"id": "tipos-provincia", "forma": "tabla-datos", "panel": {
        "titulo": titulo_literal(declarado["titulo_provincial"],
                                 Producto=producto_con_recorte(ctx, producto),
                                 desde=str(anios[0]), hasta=str(anios[-1])),
        "subtitulo": ctx.subtitulo_unidad("tn"),
        "pie": pie,
        "nota": limpiar(declarado["nota"]),
        "columnas": [{"etiqueta": declarado["encabezado_tipo"], "num": False}] + columnas_anios,
        "filas": [t[2] for t in filas],
    }}]

    filas_dto = []
    for geo in ctx.hechos.deptos_con_movimiento(producto):
        nombre = ctx.hechos.nombre[geo]
        for tipo in ctx.hechos.movimientos_con_dato(producto, geo):
            valores = [ctx.hechos.total_movimiento_depto(producto, a, geo, tipo, "peso_tn")
                       for a in anios]
            total = sum(v for v in valores if v is not None)
            filas_dto.append((pr.clave_alfabetica(nombre), -total, pr.clave_alfabetica(tipo),
                              celdas([nombre, tipo], valores)))
    if filas_dto:
        filas_dto.sort(key=lambda t: (t[0], t[1], t[2]))
        salida.append({"id": "tipos-departamento", "forma": "tabla-datos", "panel": {
            # La unica tabla del popup que no se puede leer entera de un saque: es
            # departamento X tipo de movimiento y en cebolla son 1.063 px, un tercio de todo
            # el popup. Se queda con su propio scroll y el encabezado fijo, asi que el lector
            # la recorre sin perder de vista que columna es cada anio ni empujar lo que viene
            # despues fuera de la pantalla.
            "tabla_alta": True,
            "titulo": titulo_literal(declarado["titulo_departamental"],
                                     Producto=producto_con_recorte(ctx, producto),
                                     desde=str(anios[0]), hasta=str(anios[-1])),
            "subtitulo": ctx.subtitulo_unidad("tn"),
            "pie": pie,
            "columnas": [{"etiqueta": declarado["encabezado_departamento"], "num": False},
                         {"etiqueta": declarado["encabezado_tipo"], "num": False}]
                        + columnas_anios,
            "filas": [t[3] for t in filas_dto],
        }})
    return salida


def capa_mas_informacion_intensivos(ctx, spec, pie):
    """El contenido del popup, por producto y por variante de boton.

    Dos claves por producto, una por cada bloque que JC escribe en sus observaciones:
      <producto>-dtv           los tres cortes de DTV que se construyen (F72, F73 y F74)
      <producto>-estimaciones  el mapa de calor que pide agregarle a la tabla (F80)
    """
    capa = {}
    for producto in ctx.productos:
        etiqueta = ctx.etiqueta_producto[producto]
        capa["%s-dtv" % producto] = {
            "nombre": "%s · DTV" % etiqueta,
            # El popup se dibuja como DASHBOARD (grilla de cuadros chicos), no como columna.
            "disposicion": "tablero",
            "bloques": ([{"id": "mapa-volumen", "forma": "mapa",
                          "panel": _info_dtv_mapa(ctx, spec, producto, "peso_tn", pie)}]
                        + _info_dtv_por_departamento(ctx, spec, producto, pie)
                        + _info_dtv_tipos_de_movimiento(ctx, spec, producto, pie)),
        }
        capa["%s-estimaciones" % producto] = {
            "nombre": "%s · Estimación de superficies" % etiqueta,
            "disposicion": "tablero",
            "bloques": [{"id": "mapa-superficie", "forma": "mapa",
                         "panel": _info_dtv_mapa(ctx, spec, producto, SUPERFICIE_ESTIMADA,
                                                 pie)}],
        }
    return capa


# ==========================================================================
# Base 43 · recursos forrajeros (Observatorio Forrajero Nacional)
# ==========================================================================
class ContextoForrajeras:
    """El mismo papel que `Contexto`, para la base 43. Misma interfaz publica."""

    familia = "recursos-forrajeros"

    def __init__(self, hechos):
        self.protocolo = pr.cargar_protocolo()
        self.comunes = pr.cargar_comunes(self.familia)
        self.theme = pr.cargar_theme()
        self.navegacion = pr.cargar_yaml(os.path.join(DIR_SITE, "navegacion.yaml"))
        self.hechos = hechos
        self.colores = pr.Colores(self.protocolo, self.comunes, self.theme)
        self.notas = self.comunes["notas_metodologicas"]

        # QUE QUINCENA representa al mes. Es la regla de negocio mas importante de la seccion y
        # vive en el spec, no aca: JC arma sus cuadros con la PRIMERA, y tiene un buen motivo
        # que no escribe -la primera es la serie completa (los 12 meses de todos los anios) y a
        # la segunda le falta un mes por anio-. Verificado contra su maqueta: enero de 2023,
        # "Muy bajo", su cuadro dice 3.848.473 ha y la primera quincena da 3.848.473 clavado.
        self.quincena = self.comunes["agregacion_mensual"]["quincena"]
        # La ventana la decide el spec, no el dato: JC dibuja desde 2023 y la base trae desde
        # 2020 (ver `ventana` en los comunes). Un `hasta` nulo es "hasta donde llegue la
        # fuente", para que el mes nuevo aparezca solo en la proxima publicacion.
        ventana = self.comunes["ventana"]
        self.meses = [(a, m) for a, m in hechos.meses_de(self.quincena)
                      if a >= ventana["desde"]
                      and (ventana.get("hasta") is None or a <= ventana["hasta"])]
        self.anios = sorted({a for a, _ in self.meses})

        # El color de las seis bandas. NO es una rampa de magnitud ni una paleta libre: la
        # escala esta ORDENADA y tiene centro ("Promedio"), asi que es una divergente, mas un
        # gris propio para la sexta, que no es una banda sino el territorio sin clasificar.
        declarado = self.comunes["presentacion"]["colores_de_las_bandas"]
        self.color_banda = dict(declarado["hex"])
        self.etiqueta_banda = {b["id"]: b["etiqueta"] for b in self.comunes["bandas"]}
        self.bandas = [b["id"] for b in self.comunes["bandas"]]

    def pie(self, spec):
        esperado = (spec.get("fuente") or {}).get("organismo_esperado")
        reales = sorted(self.hechos.fuentes)
        if esperado and reales != [esperado]:
            raise pr.ErrorDeProtocolo(
                "%s espera fuente %r y el mart trae %r" % (spec["slug_vista"], esperado, reales))
        return pr.pie_de_fuente(self.protocolo, reales,
                                (spec.get("fuente") or {}).get("publicacion"))

    def subtitulo_unidad(self, unidad):
        return pr.subtitulo_por_unidad(self.protocolo, unidad)

    def texto(self, valor, medida="superficie_ha"):
        """Hectareas enteras y porcentajes con un decimal, como los escribe JC."""
        if valor is None:
            return "S/D"
        if medida == "participacion":
            return pr.fmt_numero(valor * 100.0, 1) + "%"
        return pr.fmt_numero(valor, 0)

    def eje(self, valores, unidad):
        limpios = [v for v in valores if v is not None]
        marcas = pr.marcas_eje(min(limpios + [0.0]), max(limpios + [0.0]))
        return {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
                "etiquetas": {clave_js(m): pr.fmt_numero(m, 0) for m in marcas["marcas"]},
                "nombre": FORRAJERAS_EJE[unidad], "minimo": minimo_rotuladas()}

    def notas_de(self, spec, extra=()):
        ids = list(spec.get("notas_metodologicas") or []) + list(extra)
        vistas, salida = set(), []
        for nota_id in ids:
            if nota_id in vistas or nota_id not in self.notas:
                continue
            vistas.add(nota_id)
            salida.append({"titulo": self.notas[nota_id]["titulo"],
                           "texto": limpiar(self.notas[nota_id]["texto"])})
        return salida


FORRAJERAS_EJE = {"ha": "Hectáreas", "%": "Porcentaje"}
FORRAJERAS_UNIDAD = {"superficie_ha": "ha", "participacion": "%"}


def _forraje_area(ctx, geo):
    return "Total" if geo is None else "Dto " + ctx.hechos.nombre[geo]


def _forraje_categorias(ctx):
    """Las etiquetas del eje horizontal: un mes, con el anio rotulado aparte."""
    return [{"texto": MESES_CORTOS_FORRAJE[mes - 1], "grupo": str(anio)}
            for anio, mes in ctx.meses]


MESES_CORTOS_FORRAJE = ["ene", "feb", "mar", "abr", "may", "jun",
                        "jul", "ago", "sep", "oct", "nov", "dic"]


def _forraje_serie(ctx, banda, medida, geo):
    return [ctx.hechos.valor(a, m, ctx.quincena, banda, medida, geo) for a, m in ctx.meses]


def panel_forraje_tabla(ctx, spec, medida, geo, pie):
    """Una de las dos tablas de JC: meses en las filas, bandas en las columnas.

    La de PORCENTAJE lleva las cinco bandas y cierra en 100%; la de HECTAREAS lleva las seis,
    porque la superficie sin clasificar se puede leer sin deformar el reparto. No es un
    descuido de JC: son dos denominadores distintos y los dos estan bien
    (_comunes-base-43.dos_denominadores).
    """
    declarado = spec["paneles"]["tabla-" + ("pct" if medida == "participacion" else "ha")]
    bandas = [b for b in ctx.bandas if medida == "superficie_ha" or b != "sin_dato"]
    # Un RECUADRO por año (pedido de Francisco, 7-oct-2026): el año deja de ser una columna
    # combinada y pasa a ser el título de su tarjeta, con su propio encabezado de bandas. JC
    # dibuja "2023 | ene" en una tabla corrida; con 40 meses seguidos separar por año se lee
    # mejor y el sitio ya sabe dibujar `bloques` (cada uno con su título).
    columnas = [{"etiqueta": "", "num": False}]
    columnas += [{"etiqueta": ctx.etiqueta_banda[b], "num": True} for b in bandas]
    if declarado.get("columna_total"):
        columnas.append({"etiqueta": declarado["columna_total"], "num": True})
    por_anio = {}
    for anio, mes in ctx.meses:
        celdas = [MESES_CORTOS_FORRAJE[mes - 1]]
        suma = 0.0
        for b in bandas:
            v = ctx.hechos.valor(anio, mes, ctx.quincena, b, medida, geo)
            celdas.append(ctx.texto(v, medida))
            if v is not None:
                suma += v
        if declarado.get("columna_total"):
            celdas.append(ctx.texto(suma, medida))
        por_anio.setdefault(anio, []).append({"celdas": celdas})
    return {
        # SIN TITULO de tabla: las de la hoja "Agri 3" arrancan en su fila de encabezados. El
        # unico titulo es el de cada recuadro, que es el año.
        "titulo": "",
        "subtitulo": "",
        "pie": pie,
        "nota": limpiar(declarado.get("nota") or ""),
        "bloques": [{"titulo": str(anio), "columnas": columnas, "filas": filas}
                    for anio, filas in por_anio.items()],
    }


def panel_forraje_apiladas(ctx, spec, geo, pie):
    """El grafico de composicion: barras apiladas AL 100%, una serie por banda.

    Lleva las SEIS, incluida la sin clasificar: la pregunta de este cuadro es como se reparte
    TODO el territorio, y dejarla afuera haria que la barra mintiera sobre el tamanio del resto.
    """
    declarado = spec["paneles"]["grafico-pct"]
    series, totales = [], []
    for banda in ctx.bandas:
        puntos = _forraje_serie(ctx, banda, "superficie_ha", geo)
        series.append({"nombre": ctx.etiqueta_banda[banda],
                       "color": ctx.color_banda[banda],
                       "puntos": puntos,
                       # El texto del tooltip lo compone el BUILD, como en todo el sitio: dice
                       # las dos lecturas juntas, que parte del territorio es y cuanto es eso.
                       "textos": []})
    for i in range(len(ctx.meses)):
        suma = sum(s["puntos"][i] or 0.0 for s in series)
        totales.append(pr.fmt_numero(suma, 0) + " ha")
        for s in series:
            v = s["puntos"][i]
            if v is None:
                s["textos"].append("S/D")
            else:
                s["textos"].append("%s · %s ha" % (
                    pr.fmt_numero(v / suma * 100.0, 1) + "%" if suma else "S/D",
                    pr.fmt_numero(v, 0)))
    categorias = _forraje_categorias(ctx)
    return {
        "titulo": titulo_literal(
            declarado["titulo_protocolo_departamento"] if geo else declarado["titulo_protocolo"],
            Departamento=ctx.hechos.nombre[geo] if geo else ""),
        "subtitulo": declarado.get("subtitulo", ""),
        "pie": pie,
        "x": [c["texto"] for c in categorias],
        "grupos": [c["grupo"] for c in categorias],
        "etiquetas": ["%s %s" % (c["texto"], c["grupo"]) for c in categorias],
        # Al 100%: el eje es porcentaje y cada barra reparte su propio total. El dibujante
        # normaliza; el dato que viaja son las HECTAREAS, para que el tooltip pueda decir
        # cuantas hectareas son ademas de que porcentaje representan.
        "al_cien": True,
        "eje": {"min": 0, "max": 1, "paso": 0.1,
                "etiquetas": {clave_js(i / 10.0): "%d%%" % (i * 10) for i in range(11)},
                "nombre": "Porcentaje", "minimo": minimo_rotuladas()},
        "series": series,
        "totales": totales,
    }


def panel_forraje_lineas(ctx, spec, geo, pie):
    """El otro grafico de JC: seis lineas en hectareas, una por banda.

    Sin apilar, a proposito: la pregunta de este cuadro es cuantas hectareas tuvo cada banda,
    no como se repartio el total, que ya lo contesta el de porcentaje.
    """
    declarado = spec["paneles"]["grafico-ha"]
    categorias = _forraje_categorias(ctx)
    series, todos = [], []
    for banda in ctx.bandas:
        puntos = _forraje_serie(ctx, banda, "superficie_ha", geo)
        todos.extend(v for v in puntos if v is not None)
        series.append({"nombre": ctx.etiqueta_banda[banda],
                       "color": ctx.color_banda[banda],
                       "apilado": False,
                       "puntos": puntos,
                       "textos": [ctx.texto(v) + " ha" if v is not None else "S/D"
                                  for v in puntos]})
    return {
        "titulo": titulo_literal(
            declarado["titulo_protocolo_departamento"] if geo else declarado["titulo_protocolo"],
            Departamento=ctx.hechos.nombre[geo] if geo else ""),
        "subtitulo": ctx.subtitulo_unidad("ha"),
        "pie": pie,
        "nota": limpiar(declarado.get("nota") or ""),
        "x": [c["texto"] for c in categorias],
        "grupos": [c["grupo"] for c in categorias],
        "etiquetas": ["%s %s" % (c["texto"], c["grupo"]) for c in categorias],
        "eje": ctx.eje(todos, "ha"),
        "series": series,
    }


def panel_forraje_mapa(ctx, spec, geo, pie):
    """El mapa, que acá es SELECTOR y no mapa de calor.

    Lo decide JC, hoja "Agri 3", celda E85: "NO se plantea mapa porque las variables son muchas
    y la lectura sería compleja a nivel departamental". Y en la hoja departamental, celda E106:
    "Desde el mapa se podrán seleccionar los departamentos a visualizar". O sea: el mapa está
    para elegir, no para leer una variable. Por eso todos los departamentos con dato van del
    mismo color y el elegido se marca con las reglas de siempre.
    """
    declarado = spec["paneles"]["mapa"]
    nombres = dict(ctx.hechos.nombre)
    for geo_id, nombre in nombres_extra_geojson().items():
        nombres.setdefault(geo_id, nombre)
    con_dato = set(ctx.hechos.deptos_con_dato())
    color = ctx.colores.solido("superficie_ha")
    deptos = []
    for geo_id in sorted(nombres_mapa_solo_deptos(nombres)):
        tiene = geo_id in con_dato
        deptos.append({
            "id": geo_id, "nombre": nombres[geo_id],
            # `v` es lo que el cliente mira para saber si el clic hace algo. No es una
            # magnitud: es "tiene datos o no". El mapa no pinta ninguna variable.
            "v": 1 if tiene else None,
            "t": "" if tiene else "Sin datos",
            "color": color if tiene else ctx.colores.sin_dato,
            "filas": [],
        })
    return {
        "titulo": "",
        "subtitulo": "",
        "pie": pie,
        "geojson": GEOJSON,
        "accion": declarado.get("rotulo_accion"),
        "accion_con_departamento": (declarado.get("seleccion_departamento") or {}).get(
            "rotulo_cambiar"),
        "rotulos": bool(declarado.get("rotulos_departamento")),
        "selecciona": True,
        "ficha": None,
        "aspecto": aspecto_mapa(), "relacion": relacion_mapa(),
        "deptos": deptos,
        "unidad": "",
        # Sin escala: no hay magnitud que escalar. El cuadro muestra el mapa y su invitacion.
        "escala": {"tramos": [], "unidad": ""},
        "total": "",
    }


def capa_departamental_forrajeras(ctx, spec, pie):
    """Un archivo por departamento con los cuatro cuadros recortados a el.

    Mismo criterio que en cultivos extensivos: el mapa no cambia con el departamento y pesa, asi
    que no entra en la clave del combo. El navegador baja el departamento recien al clickearlo y
    lo superpone sobre el combo provincial.
    """
    capa = {}
    for geo in ctx.hechos.deptos_con_dato():
        capa[geo] = {
            "nombre": ctx.hechos.nombre[geo],
            # Sin filtros, la clave del combo es la cadena vacia: la seccion no tiene producto
            # ni campaña que elegir, el sujeto es el territorio.
            "claves": [""],
            "combos": {"": {"paneles": {
                "tabla-pct": panel_forraje_tabla(ctx, spec, "participacion", geo, pie),
                "tabla-ha": panel_forraje_tabla(ctx, spec, "superficie_ha", geo, pie),
                "grafico-pct": panel_forraje_apiladas(ctx, spec, geo, pie),
                "grafico-ha": panel_forraje_lineas(ctx, spec, geo, pie),
            }}},
        }
    return capa


# --------------------------------------------------------------------------
# 43-mapas-forrajeros · la galeria de mapas del Observatorio
# --------------------------------------------------------------------------
MESES_FORRAJE_LARGOS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
                        "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


def _periodo_de_quincena(anio, quincena, dias):
    """(desde, hasta) de la quincena N del anio, en texto: ("7 abril", "22 abril").

    La quincena N cubre los dias [1 + dias*(N-1), dias*N] del anio. Son tramos de `dias` dias
    corridos -16, no medios meses-, asi que la fecha se corre a lo largo del anio.

    Verificado dos veces y por eso se calcula en vez de escribirse a mano: contra los cinco
    rotulos que JC escribe en su hoja ("Mapa 22 marzo al 6 abril" es la F6, etc.) y contra el
    periodo impreso DENTRO de las imagenes (la F7 de 2026 dice "7 abril - 22 abril 2026").
    Asi, un mapa nuevo aparece solo: se copia el PNG y listo.
    """
    import datetime
    primero = datetime.date(anio, 1, 1) + datetime.timedelta(days=dias * (quincena - 1))
    ultimo = datetime.date(anio, 1, 1) + datetime.timedelta(days=dias * quincena - 1)
    return ("%d %s" % (primero.day, MESES_FORRAJE_LARGOS[primero.month - 1]),
            "%d %s" % (ultimo.day, MESES_FORRAJE_LARGOS[ultimo.month - 1]))


def mapas_forrajeros(spec):
    """[{clave, anio, quincena, rotulo, mini, grande}] en el orden que pide el spec.

    Lee la CARPETA, no una lista escrita a mano: el dia que entre la quincena siguiente alcanza
    con copiar su PNG. Un archivo cuyo nombre no se entienda corta el build, para que un mapa
    no se pierda en silencio.
    """
    import re
    carpeta = os.path.join(RAIZ, spec["assets"]["carpeta"])
    if not os.path.isdir(carpeta):
        raise pr.ErrorDeProtocolo(
            "Falta la carpeta de mapas %s que declara %s" % (carpeta, spec["slug_vista"]))
    patron = re.compile(spec["assets"]["patron"])
    salida = {}
    for nombre in sorted(os.listdir(carpeta)):
        if not nombre.lower().endswith(".png"):
            continue
        m = patron.match(nombre)
        if not m:
            raise pr.ErrorDeProtocolo(
                "El archivo %s de la carpeta de mapas no sigue el patron %s. Renombralo: un "
                "mapa no se descarta en silencio." % (nombre, spec["assets"]["patron"]))
        anio, quincena = int(m.group("anio")), int(m.group("quincena"))
        clave = "%d-F%02d" % (anio, quincena)
        entrada = salida.setdefault(clave, {"anio": anio, "quincena": quincena})
        entrada["mini" if m.group("mini") else "grande"] = (
            "%s/mapas/%s" % (PREFIJO, nombre))
    faltan = [c for c, e in salida.items() if "grande" not in e or "mini" not in e]
    if faltan:
        raise pr.ErrorDeProtocolo(
            "Estos mapas no tienen su par imagen+miniatura: %s. La miniatura se genera una "
            "vez y se commitea junto al mapa." % ", ".join(sorted(faltan)))
    dias = spec["dias_por_quincena"]
    lista = []
    for clave in sorted(salida):
        e = salida[clave]
        desde, hasta = _periodo_de_quincena(e["anio"], e["quincena"], dias)
        lista.append(dict(e, clave=clave,
                          rotulo=titulo_literal(spec["rotulo"], desde=desde,
                                                hasta="%s de %d" % (hasta, e["anio"]))))
    if spec.get("orden") == "descendente":
        lista.reverse()
    return lista


def construir_galeria_mapas(ctx, spec):
    """La pagina "Mapas": un solo cuadro, con la grilla de miniaturas adentro.

    SIN filtros. La pagina es estatica: JC la quiere como una galeria en orden descendente y
    nada mas, asi que hay una sola combinacion.
    """
    vista = vista_base(ctx, spec, "galeria.html", [])
    mapas = mapas_forrajeros(spec)
    vista["combos"][""] = {"elementos": [{
        "titulo": spec["titulo_protocolo"],
        "subtitulo": spec["subtitulo_cuadro"],
        "pie": ctx.pie(spec),
        "nota": "",
        "mapas": mapas,
    }]}
    vista["mapas_a_copiar"] = spec["assets"]["carpeta"]
    return vista


def construir_tablero_forrajeras(ctx, spec):
    """La pagina de datos de Pasturas y forrajes (hojas "Agri 3" y "Agri 3-b" de JC).

    Las dos hojas son la MISMA pagina con otro recorte, asi que se construyen como una sola y
    el mapa hace de selector: es el mismo mecanismo de la hoja "Agri 1 Dto" de cultivos
    extensivos y es lo que JC pide en la celda E106 ("Desde el mapa se podrán seleccionar los
    departamentos a visualizar").

    SIN filtros: la seccion no tiene producto que elegir -el sujeto es el territorio- y los
    cuatro cuadros dibujan la serie entera. El unico "filtro" es el departamento, y lo mueve el
    mapa.
    """
    tablero = tablero_base(ctx, spec, [])
    pie = ctx.pie(spec)
    # Los cuatro cuadros de la hoja "Agri 3" MAS el mapa, que es el unico panel que no se
    # dibuja siempre: con un departamento elegido la pagina pasa a ser la hoja "Agri 3-b" y
    # ahi el mapa hace de selector. Quien decide si se ve es el CSS, mirando la clase que el
    # navegador le pone al tablero: el JSON es el mismo para los dos estados.
    tablero["combos"][""] = {"paneles": {
        "mapa": panel_forraje_mapa(ctx, spec, None, pie),
        "tabla-pct": panel_forraje_tabla(ctx, spec, "participacion", None, pie),
        "tabla-ha": panel_forraje_tabla(ctx, spec, "superficie_ha", None, pie),
        "grafico-pct": panel_forraje_apiladas(ctx, spec, None, pie),
        "grafico-ha": panel_forraje_lineas(ctx, spec, None, pie),
    }}
    tablero["capa_departamental"] = capa_departamental_forrajeras(ctx, spec, pie)
    return tablero


def construir_tablero_intensivos(ctx, spec):
    """El tablero de Agricultura > Cultivos intensivos: la grilla 2x2 de la hoja "Agri 2".

    Cuatro paneles con datos. Tres viajan en las combinaciones del tablero (combo, apiladas y
    tabla de superficies, que dependen del producto y del año); el de precios del MCBA tiene
    sus propios filtros y su propio JSON partido por especie, asi que no lleva combinacion.

    SIN indicadores y SIN tarjeta de contexto: la maqueta va de los selectores directo a los
    paneles (spec, `indicadores.estado: fuera-de-esta-pagina`).
    """
    tablero = tablero_base(ctx, spec, [
        # UN filtro de producto, dibujado como fila de chips dentro de los dos paneles que
        # JC le dibuja chips (el de DTV y el de estimaciones). No hay selector global arriba.
        dtv_filtro_producto_en_paneles(ctx, spec["selectores"]["producto"]),
        dtv_filtro_anio(ctx),
    ])
    tablero["particion"] = "producto"
    # El panel de precios NO entra en las combinaciones: tiene sus propios filtros y su propio
    # JSON, partido por especie (ver `construir_precios_mcba`). Se cuelga del tablero y lo
    # escribe `escribir_sitio`, que es quien tiene el escritor.
    tablero["precios"] = construir_precios_mcba(ctx, spec)
    pie = ctx.pie(spec)
    # El popup "Mas informacion". La clave de su capa es el PRODUCTO mas la variante del boton
    # (`Cebolla-dtv`), no el area: JC define dos bloques distintos y les dibuja un boton a cada
    # columna de la maqueta.
    tablero["capa_informacion_por"] = "producto"
    tablero["capa_informacion"] = capa_mas_informacion_intensivos(ctx, spec, pie)
    for producto in ctx.productos:
        for anio in ctx.anios:
            tablero["combos"]["|".join([producto, str(anio)])] = {
                "paneles": {
                    "combo": panel_combo_intensivos(ctx, spec, producto, anio, pie),
                    "apiladas": panel_apiladas_intensivos(ctx, spec, producto, anio, pie),
                    "tabla-superficie": panel_tabla_superficie(ctx, spec, producto, anio, pie),
                },
            }
    return tablero

# --------------------------------------------------------------------------
# dtv-departamento-movimientos (la unica vista de detalle de la seccion)
# --------------------------------------------------------------------------
def construir_dtv_departamento(ctx, spec):
    """Las dos salidas que pide la hoja Modelo analisis de JC, en una sola pagina: "ver todos
    los años" (ambito = Total provincia, que es como abre) y "al hacer clic en un departamento
    que se abra su informacion" (el clic del mapa llega con ?departamento=<geo_id>, el mismo
    patron que 09-departamento-datos en cultivos extensivos).

    Dos cuadros, cada uno con su titulo de protocolo: el grafico de evolucion anual y la tabla
    por año. El grafico lleva arriba los numeros del ultimo año de la ventana.
    """
    vista = vista_base(ctx, spec, "serie.html", [
        dtv_filtro_departamento(ctx),
        dtv_filtro_producto(ctx, "barra"),
    ])
    vista["particion"] = "departamento"
    vista["sin_combinacion"] = (
        "No hay DTV de este producto en este ámbito. Solo hay declaraciones de tránsito donde "
        "hubo movimiento registrado: no informar no es lo mismo que mover cero.")
    pie = ctx.pie(spec)
    ultimo = ctx.anios[-1]
    declarado_tabla = spec["tabla_por_anio"]
    spec_tabla = dict(spec, titulo_componentes=declarado_tabla["titulo_componentes"])
    columnas = [{"etiqueta": c["etiqueta"], "num": c["campo"] != "anio"}
                for c in declarado_tabla["columnas"]]
    medidas_tabla = [c["campo"] for c in declarado_tabla["columnas"] if c["campo"] != "anio"]

    for geo in ["provincia"] + list(ctx.hechos.deptos):
        ambito = None if geo == "provincia" else geo
        for producto in ctx.productos:
            toneladas = [dtv_valor(ctx, producto, a, "peso_tn", ambito) for a in ctx.anios]
            documentos = [dtv_valor(ctx, producto, a, "movimientos", ambito) for a in ctx.anios]
            if all(v is None for v in toneladas):
                continue
            valores_filtro = {"departamento": geo, "producto": producto}
            resumen = []
            for medida in spec["indicadores"]["medidas"]:
                valor = dtv_valor(ctx, producto, ultimo, medida, ambito)
                resumen.append({
                    "etiqueta": "%s · %s" % (DTV_ETIQUETA[medida],
                                             ctx.periodo_de(producto, ultimo)),
                    "valor": ctx.con_unidad(valor, medida)})
            eje_izq = ctx.eje(toneladas, "tn")
            eje_der = ctx.eje_secundario(documentos, "dtv", len(eje_izq["etiquetas"]) - 1)
            nota = ctx.aclaracion_superficie
            if ctx.cobertura[producto]:
                nota = ("La fuente entrega %s solo de %s: ningún año de este cuadro es un año "
                        "completo. " % (pr.minuscula_inicial(ctx.etiqueta_producto[producto]),
                                        ctx.cobertura[producto])) + nota
            elemento_grafico = {
                "clase": "grafico",
                "titulo": ctx.titulo(spec, valores_filtro, ctx.anios),
                "subtitulo": "En toneladas y en declaraciones de tránsito (DTV) emitidas",
                "unidad": ["tn", "dtv"],
                "pie": pie,
                "grafico": spec["grafico"],
                "x": [str(a) for a in ctx.anios],
                "series": [
                    {"nombre": DTV_ETIQUETA["peso_tn"], "tipo": "line", "eje": 0,
                     "apilado": False, "color": ctx.colores.solido("peso_tn"),
                     "v": toneladas,
                     "t": [ctx.con_unidad(v, "peso_tn") for v in toneladas],
                     "extra": [""] * len(toneladas)},
                    {"nombre": DTV_ETIQUETA["movimientos"], "tipo": "line", "eje": 1,
                     "apilado": False, "color": ctx.colores.solido("movimientos"),
                     "v": documentos,
                     "t": [ctx.con_unidad(v, "movimientos") for v in documentos],
                     "extra": [""] * len(documentos)},
                ],
                "eje": eje_izq,
                "eje2": eje_der,
                "resumen": resumen,
                "nota": nota,
            }
            filas = []
            for a in ctx.anios:
                celdas = [str(a)]
                for medida in medidas_tabla:
                    celdas.append(ctx.texto(dtv_valor(ctx, producto, a, medida, ambito), medida))
                filas.append({"celdas": celdas})
            elemento_tabla = {
                "clase": "tabla",
                "titulo": ctx.titulo(spec_tabla, valores_filtro, ctx.anios, tipo="lista"),
                "subtitulo": limpiar(spec["subtitulo"]),
                "pie": pie,
                "columnas": columnas,
                "filas": filas,
                "nota": nota,
            }
            vista["combos"]["|".join([geo, producto])] = {
                "elementos": [elemento_grafico, elemento_tabla]}
    return vista


CONSTRUCTORES = {
    "09-cultivo-mapa-sup-sembrada": construir_mapa,
    "09-cultivo-evolucion-sup-sembrada": construir_evolucion_simple,
    "09-cultivo-evolucion-prod-rendimiento": construir_evolucion_doble,
    "09-cultivo-evolucion-cosecha-produccion": construir_evolucion_cosecha_produccion,
    "09-cartera-participacion-produccion": construir_cartera_participacion,
    "09-ranking-cultivo-sup-sembrada": construir_ranking_cultivo,
    "09-cultivo-detalle-componentes": construir_detalle_componentes,
    "09-cartera-evolucion-absoluta": lambda ctx, spec: construir_cartera(ctx, spec, False),
    "09-cartera-evolucion-porcentual": lambda ctx, spec: construir_cartera(ctx, spec, True),
    "43-mapas-forrajeros": construir_galeria_mapas,
    "09-departamento-datos": construir_datos_departamento,
    "09-departamento-ficha-cultivos": construir_ficha_departamento,
    "09-departamento-cartera": construir_cartera_departamento,
    "09-departamento-evolucion-rendimientos": construir_rendimientos_departamento,
    "09-departamento-posicion-ranking": construir_posicion_ranking,
    "09-ranking-cultivo-produccion": construir_ranking_cultivo,
    "09-ranking-cultivo-rendimiento": construir_ranking_cultivo,
    "09-ranking-total-producido": construir_ranking_total,
    "09-ranking-rendimiento-promedio-3": construir_ranking_promedio3,
    "09-noa-participacion-provincia": construir_torta_noa,
    "09-pais-participacion-sde": construir_participacion_pais,

    "85-evolucion-movimientos": construir_hacienda_evolucion,
    "85-evolucion-internos": construir_hacienda_evolucion,
    "85-evolucion-extraccion": construir_hacienda_evolucion,
    "85-evolucion-introduccion": construir_hacienda_evolucion,
    "85-participacion-categorias": construir_hacienda_participacion,
    "85-ranking-departamento-origen": construir_hacienda_ranking_depto,
    "85-mapa-movimientos-departamento": construir_hacienda_mapa,
    "85-departamento-evolucion": construir_hacienda_departamento,
    "85-estacionalidad-mensual": construir_hacienda_estacionalidad,
    "85-movimientos-por-motivo": construir_hacienda_motivo,
    "85-extraccion-por-provincia-destino": construir_hacienda_contraparte,
    "85-introduccion-por-provincia-origen": construir_hacienda_contraparte,
    "85-balance-introduccion-extraccion": construir_hacienda_balance,
    "85-matriz-od-interna": construir_hacienda_matriz,
    "85-tambos-engorde-corral": construir_hacienda_tambos,

    "dtv-departamento-movimientos": construir_dtv_departamento,
}


# ===========================================================================
# TABLEROS  (rediseño del 2026-08-03)
# ===========================================================================
# JC rechazo el sitio anterior en la reunion del 3-ago: "parecia un informe, no un tablero".
# El tablero es la respuesta. Una pantalla por base: cuatro indicadores de cabecera y cuatro
# paneles compactos, con las vistas de detalle a un click. Layout, paleta y jerarquia salen del
# mockup aprobado por Francisco, archivado en specs/fuentes/.
#
# Un tablero NO reusa el JSON de las vistas de detalle: recalcula lo suyo, mas chico. Es a
# proposito. Cada vista de detalle esta filtrada por lo suyo (el ranking por estacion, el mapa
# por cultivo, el anillo del NOA por campaña) y hacer que un filtro global calzara en todas
# hubiera pedido una capa de traduccion en JavaScript que despues nadie puede leer. Se paga con
# algo de calculo repetido aca y se cobra en que el tablero es un constructor mas, igual a los
# otros veinte de este archivo.

TODOS = "todos"    # valor del filtro `cultivo` que suma todos los cultivos de la campaña


def indicador(etiqueta, valor, unidad, medida, previo, etiqueta_previo, formato=None):
    """Una tarjeta de indicador: numero grande, unidad chica y variacion contra el periodo previo.

    `valor` y `previo` son numeros crudos. La variacion se calcula SIEMPRE sobre el crudo, nunca
    sobre el redondeado de pantalla (misma regla que Precision).
    """
    if valor is None:
        return {"etiqueta": etiqueta, "valor": "S/D", "unidad": unidad, "var": None}
    texto, prefijo = (formato or pr.fmt_compacto)(valor)
    variacion = None
    if previo:
        cambio = valor / previo - 1
        variacion = {
            "texto": texto_variacion(cambio),
            "contra": "vs %s" % etiqueta_previo,
            "clase": "var-pos" if cambio > 0 else ("var-neg" if cambio < 0 else "var-cero"),
        }
    return {"etiqueta": etiqueta, "valor": texto,
            "unidad": (prefijo + " " + unidad).strip(), "var": variacion}


# El valor de `paneles.mapa.click_departamento` que significa "no navega a ninguna pagina:
# cambia los datos de este mismo tablero" (hoja "Agri 1 Dto" de la maqueta de JC).
EN_LA_MISMA_VISTA = "en-la-misma-vista"


def panel_vacio(titulo, motivo):
    """Un panel sin datos dice POR QUE no los tiene. Nunca se dibuja un panel en blanco."""
    return {"titulo": titulo, "vacio": motivo}


# --------------------------------------------------------------------------
# Tablero de la base 9 (cultivos extensivos)
# --------------------------------------------------------------------------
def colores_por_cultivo(colores, hechos, campania):
    """El color fijo de cada cultivo. Dos reglas, y las dos importan:

    1. SE REPARTE POR IMPORTANCIA, no por abecedario. Los primeros colores de la paleta son los
       de la maqueta de JC, y tienen que caer sobre los cultivos que de verdad se ven -soja,
       maiz, algodon, trigo, sorgo- y no sobre los primeros del abecedario (alpiste, arroz,
       avena). El orden es por produccion total de la ventana, de mayor a menor. Con eso el
       anillo queda con los mismos colores que el de su maqueta.
    2. EL AGREGADO Y EL SIMPLE DEL MISMO CULTIVO COMPARTEN COLOR. "Soja" y "Soja total" son el
       mismo cultivo (el titulo de los dos es "Soja"): darles colores distintos era un error
       propio, y ademas cada uno se llevaba un lugar de la paleta y corria a los demas.

    Por que la importancia se mide en la campaña POR DEFECTO y no sumando toda la ventana:
    porque el anillo de JC -el cuadro donde estos colores se leen- es de UNA campaña, la
    ultima. Sumando las diez, el maiz le pasa a la soja y el anillo sale con los colores
    cambiados respecto de su dibujo. Sigue siendo un solo calculo para todo el sitio: la
    campaña por defecto es un dato del protocolo, no algo que el lector pueda mover.

    El color sigue siendo FIJO por cultivo: el orden se calcula UNA sola vez sobre toda la base,
    no por cuadro ni por campaña, asi que un cultivo no cambia de color entre vistas
    (`_comunes-base-9.uniformidad.regla_color_cultivo`). Los empates y los cultivos sin
    produccion informada caen en orden alfabetico, para que el build sea deterministico.
    """
    total = {}
    for cultivo in hechos.rol:
        suma = 0.0
        for geo in hechos.deptos:
            valor, _ = valor_util(hechos.medidas(geo, campania, cultivo), "produccion_tn")
            if valor:
                suma += valor
        total[cultivo] = suma
    grupos = {}
    for cultivo in hechos.rol:
        grupos.setdefault(hechos.cultivo_para_titulo(cultivo), []).append(cultivo)
    # Los COMPONENTES van al final. "Soja 1ra" y "Soja 2da" son el desglose de la soja y solo
    # se dibujan en la vista de componentes; si compiten por lugar en la paleta -y compiten,
    # porque la soja de primera produce mas que el algodon- corren a los cultivos que si se
    # ven en el anillo y en las barras, que es donde estos colores se leen.
    def principal(grupo):
        return any(hechos.rol.get(c) in ("agregado", "simple") for c in grupos[grupo])
    orden = sorted(grupos, key=lambda g: (0 if principal(g) else 1,
                                          -max(total[c] for c in grupos[g]),
                                          pr.clave_alfabetica(g)))
    del_grupo = colores.por_categoria(orden, respetar_orden=True)
    return {c: del_grupo[g] for g, cultivos in grupos.items() for c in cultivos}


def cultivos_del_filtro(ctx, cultivo):
    # "Todos" es un AGREGADO: suma todos los cultivos de la fuente, tambien los que no tienen
    # chip (universo_visible: visible no es lo mismo que incluido en agregados). Los numeros
    # que valido JC (produccion fina y gruesa 6.016.454 tn) salen de esta lista completa.
    return cultivos_con_datos(ctx) if cultivo == TODOS else [cultivo]


def total_provincia_cultivos(ctx, campania, cultivos, medida, geos=None):
    """Suma departamental de una medida. Devuelve None si ningun departamento informo.

    Se suma por departamento y no se lee la fila provincial de la fuente por el mismo motivo que
    el ranking total: cuando el filtro es un subconjunto de cultivos, la fila provincial no
    existe y las dos formas de contar tienen que dar lo mismo en todo el sitio.

    `geos` recorta el universo geografico: None (lo normal) suma TODA la provincia; una lista
    de un solo departamento da el mismo numero para ese departamento. Es lo que permite que el
    tablero muestre los datos del departamento elegido sin una segunda forma de contar
    (Francisco, 30-sep-2026; hoja "Agri 1 Dto" de la maqueta).
    """
    hechos = ctx.hechos
    suma, hubo = 0.0, False
    for geo in (hechos.deptos if geos is None else geos):
        for cultivo in cultivos:
            valor, _ = valor_util(hechos.medidas(geo, campania, cultivo), medida)
            if valor is not None:
                suma += valor
                hubo = True
    return suma if hubo else None


def medida_provincial(ctx, campania, cultivos, medida, geos=None):
    """El rendimiento no se suma ni se promedia: se recalcula produccion/superficie cosechada.

    Con `geos` la cuenta es la MISMA acotada a esos departamentos (ver
    total_provincia_cultivos): el rendimiento departamental tampoco se promedia.
    """
    if medida != "rendimiento_kg_ha":
        return total_provincia_cultivos(ctx, campania, cultivos, medida, geos)
    produccion = total_provincia_cultivos(ctx, campania, cultivos, "produccion_tn", geos)
    cosechada = total_provincia_cultivos(ctx, campania, cultivos, "sup_cosechada_ha", geos)
    if not produccion or not cosechada:
        return None
    return produccion * 1000.0 / cosechada


def campania_previa(ctx, campania):
    orden = ctx.hechos.orden_campania
    anteriores = [c for c in ctx.ventana if orden.get(c, 0) < orden.get(campania, 0)]
    return max(anteriores, key=lambda c: orden[c]) if anteriores else None


# Por que estos tres numeros NO se muestran con el filtro en "Todos": reglas de agregacion de
# JC (_protocolo-presentacion.formato_v1.agregacion). El texto va en pantalla, no en un log.
MOTIVO_TODOS_SUPERFICIE = (
    "Con «Todos» la superficie no se muestra: los cultivos de invierno y de verano comparten "
    "lote, y sumarlos contaría las mismas hectáreas dos veces. Seleccione un cultivo.")
MOTIVO_TODOS_RENDIMIENTO = (
    "El rendimiento es una variable única de cada cultivo: no existe un rendimiento de todos "
    "los cultivos mezclados. Seleccione un cultivo.")
MOTIVO_TODOS = {"sup_sembrada_ha": MOTIVO_TODOS_SUPERFICIE,
                "sup_cosechada_ha": MOTIVO_TODOS_SUPERFICIE,
                "rendimiento_kg_ha": MOTIVO_TODOS_RENDIMIENTO}


def indicadores_cultivos(ctx, spec, campania, cultivos, todos=False, geos=None):
    """La secuencia FIJA de JC: sembrada, cosechada, produccion, rendimiento (formato_v1).

    SIN variacion contra la campaña anterior: solo el valor con su unidad, como el mockup
    (JC, tercera tanda del 10-ago: "NO había que poner la diferencia con la campaña anterior";
    regla formato_v1.tercera_tanda.kpis_sin_variacion y spec `indicadores.sin_variacion`).

    Con el filtro en "Todos" quedan solo los indicadores legales: la produccion (las toneladas
    se suman entre estaciones), rotulada "(fina y gruesa)" como la rotula JC. Los otros tres no
    se muestran (spec, `con_cultivo_todos`; backlog pregunta 29).
    """
    salida = []
    for declarado in spec["indicadores"]["items"]:
        medida = declarado["medida"]
        if todos and medida != "produccion_tn":
            continue
        etiqueta = declarado["etiqueta"] + (" (fina y gruesa)" if todos else "")
        # Numero COMPLETO y no compacto ("1.415.045 ha", no "1,42 M ha*"): es como los
        # escribe JC en sus recuadros y como se ve en la captura del 10-ago (tema_visual).
        # Al no abreviar, la nota de asteriscos queda vacia y no ocupa renglon.
        completo = (lambda m: lambda v: (ctx.precision.texto(v, m, "provincia"), ""))(medida)
        salida.append(indicador(
            etiqueta,
            medida_provincial(ctx, campania, cultivos, medida, geos),
            declarado["unidad"], medida,
            None,        # sin campaña previa: la variacion esta PROHIBIDA en estos KPIs
            None, formato=completo))
    return salida


def titulo_literal(plantilla, **valores):
    """Titulos del tablero de cultivos: plantilla LITERAL del mockup de JC, con los unicos
    slots dinamicos que admite la regla (formato_v1.tercera_tanda.titulos_del_tablero_literales:
    {Cultivo}, {campania}, {desde}, {hasta}). Sustitucion de strings y nada mas."""
    for clave, valor in valores.items():
        plantilla = plantilla.replace("{%s}" % clave, valor)
    return plantilla


def panel_anillo_participacion(ctx, spec, campania, pie, geos=None, area=None):
    """El anillo del mockup de JC: participacion de cada cultivo en la produccion provincial
    de la campaña, top 5 + Resto, "(fina y gruesa)". NO sigue el selector de cultivo: muestra
    todos por diseño, y la nota lo dice (formato_v1.parametros_explicitos)."""
    declarado = spec["paneles"]["anillo"]
    hechos = ctx.hechos
    # Suma departamental y no fila provincial: la fila 'Total provincia' de Poroto total no
    # existe en la fuente y el poroto quedaria fuera del anillo. Es la misma regla de conteo
    # del resto del tablero (`total_provincia_cultivos`) y reproduce el 48,1% de soja del
    # mockup de JC (hoja Data, 2024/25).
    # cultivos_con_datos y NO cultivos_visibles a proposito: el anillo es un AGREGADO y se
    # calcula sobre todos los cultivos de la fuente; los que no tienen chip caen en "Resto"
    # (universo_visible: visible no es incluido en agregados). Total validado: 6.016.454 tn.
    partes = []
    for cultivo in cultivos_con_datos(ctx):
        valor = total_provincia_cultivos(ctx, campania, [cultivo], declarado["medida"], geos)
        if valor:
            partes.append((cultivo, valor))
    # Con un departamento elegido el titulo es OTRA plantilla literal de JC y no la provincial
    # con un agregado: en su hoja "Agri 1 Dto" escribe "Departamento ALBERDI Campaña 2024/25".
    titulo = titulo_literal(
        declarado["titulo_protocolo_departamento"] if area else declarado["titulo_protocolo"],
        campania=campania, Departamento=area or "")
    if not partes:
        return panel_vacio(titulo, "Sin producción informada en la campaña elegida.")
    partes.sort(key=lambda t: (-t[1], pr.clave_alfabetica(t[0])))
    total = sum(v for _, v in partes)
    principales = partes[:declarado["top_n"]]
    resto = partes[declarado["top_n"]:]
    porciones = [
        {"n": hechos.cultivo_para_titulo(cultivo), "v": valor,
         "t": ctx.precision.texto(valor, "produccion_tn", "provincia") + " tn",
         "pct": pr.fmt_pct(valor / total * 100, 1),
         "color": ctx.color_cultivo[cultivo]}
        for cultivo, valor in principales]
    if resto:
        suma_resto = sum(v for _, v in resto)
        porciones.append({
            "n": declarado["resto"], "v": suma_resto,
            "t": ctx.precision.texto(suma_resto, "produccion_tn", "provincia") + " tn",
            "pct": pr.fmt_pct(suma_resto / total * 100, 1),
            # El Resto no es un cultivo: no le toca color de la paleta categorica. Gris de
            # apoyo del theme, que no compite con ningun cultivo real.
            "color": ctx.theme["colores"]["texto_apoyo"]})
    nota = ("Muestra todos los cultivos del departamento en la campaña: no sigue el selector "
            "de cultivo." if area else
            "Muestra todos los cultivos de la campaña: no sigue el selector de cultivo.")
    if resto:
        nota += " «%s» agrupa los %d cultivos restantes." % (declarado["resto"], len(resto))
    return {
        # Titulo LITERAL del mockup, con la campaña como unico slot (tercera tanda).
        "titulo": titulo,
        "subtitulo": "",
        "pie": pie,
        # SIN cifra central (cuarta tanda, anillo_sin_cifra_central: "queda muy chico por el
        # numero en el medio; prefiero sacarlo y que quede bien"): el donut usa el espacio del
        # panel y el total, que no se publica sin universo, va como linea al pie del cuadro,
        # rotulado "(fina y gruesa)" como lo rotula JC. Los tableros de ganaderia conservan su
        # total al centro: el JSON manda (tablero.js dibuja el centro solo si viene `centro`).
        "total_linea": "Total: %s tn (fina y gruesa)"
                       % ctx.precision.texto(total, "produccion_tn", "provincia"),
        "porciones": porciones,
        "nota": nota,
    }


def panel_mapa_cultivos(ctx, spec, campania, cultivos, variable, pie, todos=False):
    # El panel del mapa NO lleva titulo propio: en el mockup arriba va solo el rotulo
    # "Seleccione departamento" (spec, paneles.mapa.rotulo_accion; tercera_tanda.mapa_grande).
    if todos and variable != "produccion_tn":
        return panel_vacio("", MOTIVO_TODOS[variable])
    hechos = ctx.hechos
    nombres_mapa = dict(hechos.nombre)
    for geo_id, nombre in nombres_extra_geojson().items():
        nombres_mapa.setdefault(geo_id, nombre)
    deptos, con_dato = [], []
    for geo in sorted(nombres_mapa_solo_deptos(nombres_mapa)):
        if variable == "rendimiento_kg_ha":
            produccion = suma_depto(ctx, geo, campania, cultivos, "produccion_tn")
            cosechada = suma_depto(ctx, geo, campania, cultivos, "sup_cosechada_ha")
            valor = (produccion * 1000.0 / cosechada) if produccion and cosechada else None
        else:
            valor = suma_depto(ctx, geo, campania, cultivos, variable)
        # `filas`: el mouseover muestra el NOMBRE y los datos de la seleccion vigente, nunca
        # el geo_id (cuarta tanda, tooltips_con_nombre_y_datos). La lectura rapida es por
        # hover; el click al dato departamental se mantiene.
        deptos.append({"id": geo, "nombre": nombres_mapa[geo], "v": valor,
                       "filas": tooltip_depto_cultivos(ctx, geo, campania, cultivos, todos)})
        if valor is not None:
            con_dato.append(valor)
    if not con_dato:
        return panel_vacio("",
                           "Ningún departamento informó esta variable en la campaña elegida.")
    escala = pr.quintiles(con_dato)
    rampa = ctx.colores.rampa(variable)
    for fila in deptos:
        if fila["v"] is None:
            fila["color"] = ctx.colores.sin_dato
        else:
            fila["color"] = rampa[min(pr.clase_de(fila["v"], escala["cortes"]), len(rampa)) - 1]
        fila["t"] = ctx.precision.texto(fila["v"], variable, "departamento")
    total = medida_provincial(ctx, campania, cultivos, variable)
    subtitulo = ctx.subtitulo_unidad(UNIDAD[variable])
    if todos:
        subtitulo += " · todos los cultivos (fina y gruesa)"
    return {
        "titulo": "",
        "subtitulo": subtitulo,
        "pie": pie,
        "geojson": GEOJSON,
        # El rotulo de accion del mockup y el clic que lo cumple: el clic en un departamento
        # es la UNICA navegacion de contenido permitida (tercera_tanda.solo_tableros) y lleva
        # al dato departamental, conservando la seleccion vigente (persistencia_de_filtros).
        "accion": spec["paneles"]["mapa"].get("rotulo_accion"),
        # Si los nombres de los departamentos van ESCRITOS sobre el mapa. Lo decide el spec
        # (es un desvio de la maqueta de JC, que lo dibuja sin nombres); el navegador los
        # esconde igual si la caja queda chica para leerlos.
        "rotulos": bool(spec["paneles"]["mapa"].get("rotulos_departamento")),
        # Los dos textos que JC escribe en la hoja departamental: el titulo ARRIBA del mapa
        # ("Departamento ALBERDI") y la invitacion DEBAJO ("Seleccione otro departamento si
        # desea visualizar"), que reemplaza a "Seleccione departamento" de la hoja provincial.
        # Son plantillas con un slot: el navegador sustituye, no compone.
        "accion_con_departamento": (spec["paneles"]["mapa"].get("seleccion_departamento")
                                    or {}).get("rotulo_cambiar"),
        # A donde lleva el clic en un departamento. Con `en-la-misma-vista` NO lleva a ningun
        # lado: cambia los datos de ESTE tablero (Francisco, 30-sep-2026; hoja "Agri 1 Dto" de
        # la maqueta). `ficha` queda en None y el navegador usa `selecciona`.
        "selecciona": spec["paneles"]["mapa"]["click_departamento"] == EN_LA_MISMA_VISTA,
        "ficha": None if spec["paneles"]["mapa"]["click_departamento"] == EN_LA_MISMA_VISTA
                 else url_de_vista(ctx, spec["paneles"]["mapa"]["click_departamento"],
                                   "?departamento="),
        # Proporcion geografica correcta (tercera_tanda.mapa_grande): la caja se adapta al
        # mapa, nunca al reves. Lo aplica tablero.js como aspectScale.
        "aspecto": aspecto_mapa(), "relacion": relacion_mapa(),
        "deptos": deptos,
        "unidad": UNIDAD[variable],
        "escala": escala_del_panel_mapa(ctx, deptos, escala, rampa, UNIDAD[variable]),
        "total": ("Total provincial: %s %s"
                  % (ctx.precision.texto(total, variable, "provincia"), UNIDAD[variable]))
                 if total is not None else "Total provincial: sin dato",
    }


def suma_depto(ctx, geo, campania, cultivos, medida):
    suma, hubo = 0.0, False
    for cultivo in cultivos:
        valor, _ = valor_util(ctx.hechos.medidas(geo, campania, cultivo), medida)
        if valor is not None:
            suma += valor
            hubo = True
    return suma if hubo else None


def tooltip_depto_cultivos(ctx, geo, campania, cultivos, todos):
    """Las filas del mouseover del mapa del tablero (cuarta tanda,
    tooltips_con_nombre_y_datos): los datos del departamento para el cultivo y la campaña
    activos, en la secuencia FIJA de JC. Con "Todos" queda solo la produccion, rotulada
    "(fina y gruesa)": superficie y rendimiento no se agregan entre cultivos
    (formato_v1.agregacion)."""
    medidas = ["produccion_tn"] if todos else list(MEDIDAS)
    filas = []
    for medida in medidas:
        if medida == "rendimiento_kg_ha":
            produccion = suma_depto(ctx, geo, campania, cultivos, "produccion_tn")
            cosechada = suma_depto(ctx, geo, campania, cultivos, "sup_cosechada_ha")
            valor = (produccion * 1000.0 / cosechada) if produccion and cosechada else None
        else:
            valor = suma_depto(ctx, geo, campania, cultivos, medida)
        etiqueta = ETIQUETA_VARIABLE[medida] + (" (fina y gruesa)" if todos else "")
        filas.append([etiqueta,
                      (ctx.precision.texto(valor, medida, "departamento")
                       + " " + UNIDAD[medida]) if valor is not None else "S/D"])
    return filas


def titulo_tendencia_cultivos(ctx, declarado, cultivo_titulo, todos, area=None):
    """El titulo LITERAL del grafico de lineas del mockup (tercera tanda, backlog 31):
    "{Cultivo} - Sgo del Estero - Total - Evolución de la superficie cosechada y producción -
    Campañas {desde} a {hasta}". Slots dinamicos: cultivo y periodo, nada mas. El periodo se
    resuelve con las campañas realmente graficadas (la ventana), no con el "2013/14" del
    dibujo (backlog 32: el titulo nunca promete campañas que el grafico no muestra).

    Con el filtro en "Todos" el grafico queda en produccion sola (la superficie no se suma
    entre estaciones): la frase de la variable se ajusta a lo que de verdad se grafica,
    rotulada "(fina y gruesa)" como la rotula JC. Es la unica desviacion de la plantilla y
    existe para que el titulo no diga algo falso.
    """
    # Con un departamento elegido cambia la PLANTILLA, no se parchea la provincial: donde el
    # titulo provincial dice "Total", el de la hoja "Agri 1 Dto" dice "Departamento ALBERDI".
    # Las dos las escribio JC y las dos estan en el spec.
    plantilla = declarado["titulo_protocolo_departamento" if area else "titulo_protocolo"]
    if todos:
        plantilla = plantilla.replace(
            "Evolución de la superficie cosechada y producción",
            "Evolución de la producción (fina y gruesa)")
    return titulo_literal(plantilla, Cultivo=cultivo_titulo, Departamento=area or "",
                          desde=ctx.ventana[0], hasta=ctx.ventana[-1])


def panel_tendencia_cosecha_produccion(ctx, spec, campania, cultivos, todos, pie,
                                       cultivo_titulo, geos=None, area=None):
    """El grafico de lineas del mockup: superficie cosechada + produccion sobre UN SOLO eje
    en "Millones", visible y con su escala, como lo dibuja JC (tercera tanda,
    formato_v1.tercera_tanda.eje_vertical_visible; deroga el eje secundario que hubo antes).
    Las marcas las sigue decidiendo `marcas_eje` (minimo 5). Con el filtro en "Todos" queda
    solo la produccion: la superficie no se suma entre estaciones (formato_v1.agregacion).
    """
    declarado = spec["paneles"]["tendencia"]
    medidas = [m for m in declarado["medidas"] if not (todos and m != "produccion_tn")]
    series, crudas = [], []
    for medida in medidas:
        puntos = [medida_provincial(ctx, c, cultivos, medida, geos) for c in ctx.ventana]
        crudas.append(puntos)
        series.append({
            "nombre": ETIQUETA_VARIABLE[medida] + (" (fina y gruesa)" if todos else ""),
            "color": ctx.colores.solido(medida),
            # Color de la MISMA rampa para cuando el zoom dibuja otro cultivo encima
            # (`bloque_comparacion`): el color lo sigue mandando el tipo de variable.
            "color_comp": ctx.colores.comparacion(medida),
            "eje": 0,     # un solo eje para las dos series, como el mockup (sin secundario)
            "puntos": [ctx.precision.valor(p, medida, "provincia") if p is not None else None
                       for p in puntos],
            "textos": [ctx.precision.texto(p, medida, "provincia") + " " + UNIDAD[medida]
                       if p is not None else "S/D" for p in puntos],
        })
    titulo = titulo_tendencia_cultivos(ctx, declarado, cultivo_titulo, todos, area)
    if not any(p is not None for puntos in crudas for p in puntos):
        return panel_vacio(titulo,
                           "No hay serie para este cultivo en este departamento." if area else
                           "No hay serie para este cultivo en la ventana de campañas.")
    # Eje unico "Millones": las marcas se calculan sobre TODOS los valores de las dos series
    # juntas (comparten eje) y se rotulan divididas por millon, como lo escribe JC en su
    # grafico (0,00 a 4,00 de a 0,50).
    juntos = [p for puntos in crudas for p in puntos if p is not None]
    eje = eje_millones(juntos)
    # La unidad va ABREVIADA en el eje ("Millones"): asterisco y aclaracion al pie, como
    # exige formato_v1.unidades_abreviadas y el spec (eje_vertical.aclaracion_unidades).
    nota = ("* Eje en millones: superficie cosechada en hectáreas y producción en toneladas."
            if len(medidas) > 1 else "* Eje en millones de toneladas.")
    return {
        "titulo": titulo,
        "subtitulo": "",
        "pie": pie,
        "x": [c[2:4] + "/" + c[5:7] for c in ctx.ventana],
        "etiquetas": list(ctx.ventana),
        "actual": ctx.ventana.index(campania) if campania in ctx.ventana else None,
        "series": series,
        "eje": eje,
        "eje2": None,
        "eje_visible": True,
        # Todas las campanias rotuladas y rotadas, como las dibuja JC en el mockup
        # (protocolo, eje_horizontal). Es propio de este cuadro y no de todo tablero
        # con eje: los tableros mensuales saltean etiquetas en el eje horizontal.
        "x_completo": True,
        "medidas_extra": medidas_extra_cultivos(ctx, declarado, cultivos, todos, juntos, eje,
                                                geos),
        "nota": nota,
    }


def medidas_extra_cultivos(ctx, declarado, cultivos, todos, juntos, eje, geos=None):
    """Las segundas medidas que este cuadro ofrece en el zoom (spec, `comparacion.medidas`).

    Son las variables de la base que el grafico de JC no dibuja: la superficie SEMBRADA, que
    comparte la escala en millones con lo que ya esta dibujado, y el RENDIMIENTO, que es un
    cociente en kg/ha y necesita su propio eje a la derecha (regla 3 de JC: nunca dos escalas
    sobre el mismo eje). El rendimiento nunca se promedia: lo recalcula `medida_provincial`
    como produccion sobre superficie cosechada.

    Con el filtro en "Todos" no se ofrece ninguna: la superficie no se suma entre estaciones
    (formato_v1.agregacion) y el rendimiento sale de ella. El cuadro queda como esta y el
    desplegable no dibuja esa linea.
    """
    comparacion = declarado.get("comparacion") or {}
    pedidas = (comparacion.get("medidas") or {}).get("opciones") or []
    if todos or not pedidas:
        return []
    salida = []
    for opcion in pedidas:
        medida = opcion["v"]
        puntos = [medida_provincial(ctx, c, cultivos, medida, geos) for c in ctx.ventana]
        if not [p for p in puntos if p is not None]:
            continue
        valores = [ctx.precision.valor(p, medida, "provincia") if p is not None else None
                   for p in puntos]
        textos = [ctx.precision.texto(p, medida, "provincia") + " " + UNIDAD[medida]
                  if p is not None else "S/D" for p in puntos]
        if UNIDAD[medida] in ("ha", "tn"):
            # Misma escala en millones que el cuadro: se recalcula sobre las tres series
            # juntas para que la nueva entre entera.
            limpios = [v for v in puntos if v is not None]
            salida.append(medida_extra(ctx, medida, ETIQUETA_VARIABLE[medida], valores, textos,
                                       eje=eje_millones(juntos + limpios)))
        else:
            # Otra unidad: eje propio a la derecha, con la misma cantidad de intervalos que el
            # izquierdo para que las marcas caigan sobre las mismas lineas de grilla.
            salida.append(medida_extra(
                ctx, medida, ETIQUETA_VARIABLE[medida], valores, textos,
                eje2=ctx.eje_secundario([p for p in puntos if p is not None],
                                        UNIDAD[medida], len(eje["etiquetas"]) - 1)))
    return salida


def eje_millones(valores):
    """El eje unico "Millones" del grafico de lineas del tablero (mockup literal), con la
    escala LEGIBLE de la cuarta tanda (formato_v1.cuarta_tanda.escala_legible, Facu: "esta
    mal la escala, no se distinguen las variaciones").

    `marcas_eje` del protocolo salta de paso 500.000 a 1.000.000 (entre las mantisas 5 y 10
    no hay ninguna), asi que con maximos de entre 3,5 y 5 millones deja 4 o 5 intervalos de
    1,00 y las curvas se leen planas: es el caso que marco Facu. JC dibujo paso 0,50. Regla
    mecanica: si el eje del protocolo queda con 5 intervalos o menos, el paso se parte al
    medio y los limites quedan (ya son multiplos del paso nuevo). El minimo de 5 marcas de la
    seccion 7 se sigue cumpliendo de sobra. Para Soja reproduce exactamente el eje del dibujo
    de JC: 0,00 a 4,00 de a 0,50.

    Las etiquetas van divididas por millon con los decimales JUSTOS para que el paso no se
    redondee a cero: dos, como los escribe JC, mientras el paso lo permita; mas decimales
    solo cuando un cultivo chico deja pasos finos sobre el mismo eje en millones (un eje
    donde dos marcas consecutivas dicen lo mismo miente).
    """
    marcas = pr.marcas_eje(min(valores + [0.0]), max(valores + [0.0]))
    intervalos = int(round((marcas["max"] - marcas["min"]) / marcas["paso"]))
    if intervalos <= 5:
        paso = marcas["paso"] / 2.0
        cantidad = int(round((marcas["max"] - marcas["min"]) / paso)) + 1
        marcas = {"min": marcas["min"], "max": marcas["max"], "paso": paso,
                  "marcas": [marcas["min"] + i * paso for i in range(cantidad)]}
    decimales = 2
    while decimales < 6 and round(marcas["paso"] / 1e6, decimales) != marcas["paso"] / 1e6:
        decimales += 1
    return {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
            "etiquetas": {clave_js(m): pr.fmt_numero(m / 1e6, decimales)
                          for m in marcas["marcas"]},
            "nombre": "Millones"}


def panel_tabla_datos_cultivos(ctx, spec, campania, cultivos, todos, pie, geos=None,
                               cultivo_titulo="", area=None):
    """Forma `tabla-datos`: los numeros crudos bajo el grafico de evolucion, LITERAL al
    mockup Modelo 2 (tercera tanda del 10-ago): DOS bloques de campañas lado a lado, con las
    columnas que dibuja JC ("Campaña", "Superficie Cos. (Ha)", "Producción (Tn)",
    "Rendimiento Kg/ha") y SIN titulo de panel. Deroga la "una sola serie" de la segunda
    tanda (backlog 38). Con la ventana de 10 campañas los bloques cierran 5 y 5.

    La campaña elegida queda marcada. El rendimiento es de la fuente para un cultivo y no
    existe para "Todos" (ahi la tabla queda en produccion sola).

    Desde el 20-oct-2026 lleva TITULO si el spec lo declara (`titulo_protocolo`): revision de
    JC del 16-oct-2026, "FALTAN TITULOS DE CULTIVO... Agregar EL CULTIVO AL QUE HACE
    REFERENCIA LA TABLA". El area es "Total" o "Departamento X", como en el grafico de arriba.
    """
    declarado = spec["paneles"]["tabla-datos"]
    plantilla = declarado.get("titulo_protocolo_todos" if todos else "titulo_protocolo") or ""
    titulo = titulo_literal(plantilla, Cultivo=cultivo_titulo,
                            Area=("Departamento " + area) if area else "Total",
                            desde=ctx.ventana[0], hasta=ctx.ventana[-1])
    medidas = [m for m in declarado["medidas"] if not (todos and m != "produccion_tn")]
    # Columnas literales del mockup (spec, columnas_por_bloque), recortadas a las medidas
    # legales del filtro: la etiqueta se toma del spec por posicion de la medida.
    etiqueta_col = dict(zip(declarado["medidas"], declarado["columnas_por_bloque"][1:]))
    columnas = ([{"etiqueta": declarado["columnas_por_bloque"][0], "num": False}]
                + [{"etiqueta": etiqueta_col[m], "num": True} for m in medidas])
    filas, hubo = [], False
    for c in ctx.ventana:
        celdas = []
        for medida in medidas:
            valor = medida_provincial(ctx, c, cultivos, medida, geos)
            celdas.append(ctx.precision.texto(valor, medida, "provincia"))
            if valor is not None:
                hubo = True
        filas.append({"campania": c, "celdas": celdas, "actual": c == campania})
    if not hubo:
        return panel_vacio(titulo, "No hay datos de este cultivo en este departamento."
                           if geos else
                           "No hay datos de este cultivo en la ventana de campañas.")
    mitad = (len(filas) + 1) // 2
    bloques = [{"columnas": columnas, "filas": parte}
               for parte in (filas[:mitad], filas[mitad:]) if parte]
    return {
        "titulo": titulo,
        "subtitulo": "",
        "pie": pie,
        "bloques": bloques,
    }


def panel_top_cultivos(ctx, spec, campania, cultivos, todos, pie, cultivo_titulo):
    """La tabla de ranking del mockup (titulo y columnas de JC: "Ranking de sup. Sembrada
    sobre el total provincial"; Puesto, Departamento, Superficie Semb. (ha), % sobre Total
    prov.). Es una TABLA, no una lista de barras: tablero.js la dibuja como tabla cuando el
    panel trae `columnas`.

    Revision de JC del 16-oct-2026: (a) el titulo nombra el CULTIVO y la campaña; (b) la
    variable del ranking se elige ("producc, superf y rendim"): las tres variantes viajan en
    el panel (`variantes`) y el toggle del cuadro elige cual se ve, sin multiplicar las
    combinaciones del tablero; (c) con "Todos" hay ranking, el de PRODUCCION (fina y gruesa),
    que es la unica variable que se suma entre cultivos. Las otras dos quedan apagadas con su
    motivo. El ranking sigue siendo provincial: con un departamento elegido solo se marca su
    fila ("salvo los datos de los RANKINGS").
    """
    declarado = spec["paneles"]["top"]
    nombre = declarado.get("nombre_todos", cultivo_titulo) if todos else cultivo_titulo
    variantes = []
    for decl in declarado["variantes"]:
        medida = decl["medida"]
        titulo = titulo_literal(decl["titulo"], Cultivo=nombre, campania=campania)
        base = {"v": medida, "t": decl["etiqueta"], "titulo": titulo}
        if todos and medida in MOTIVO_TODOS:
            variantes.append(dict(base, vacio=MOTIVO_TODOS[medida]))
            continue
        filas = []
        for geo in ctx.hechos.deptos:
            valor = medida_provincial(ctx, campania, cultivos, medida, [geo])
            if valor is not None:
                filas.append((geo, ctx.hechos.nombre[geo], valor))
        if not filas:
            variantes.append(dict(base, vacio="Ningún departamento informó esta variable en "
                                              "la campaña elegida."))
            continue
        ordenados = ordenar_desc(filas)
        puesto_de = puestos([(g, v) for g, _, v in ordenados])
        recorte = ordenados[:declarado["cuantos"]]
        # El rendimiento es un cociente: no tiene "% sobre el total" (no hay total que sumar).
        con_pct = len(decl["columnas"]) > 3
        total = (total_provincia_cultivos(ctx, campania, cultivos, medida)
                 if con_pct else None)
        etiquetas = decl["columnas"]
        columnas = [{"etiqueta": etiquetas[0], "num": False},
                    {"etiqueta": etiquetas[1], "num": False},
                    {"etiqueta": etiquetas[2], "num": True}]
        if con_pct:
            columnas.append({"etiqueta": etiquetas[3], "num": True})
        variantes.append(dict(base, columnas=columnas, filas=[
            # `geo` no se dibuja: le sirve al navegador para marcar la fila del departamento
            # elegido, que es lo que JC resalta en su hoja "Agri 1 Dto".
            {"geo": geo,
             "celdas": ["%d°" % puesto_de[geo], nombre_geo,
                        ctx.precision.texto(valor, medida, "departamento")]
             + ([participacion_texto(valor, total)] if con_pct else [])}
            for geo, nombre_geo, valor in recorte]))
    # Abre en la primera variante con datos: la de la maqueta (superficie sembrada) para un
    # cultivo, la produccion para "Todos".
    defecto = next((v["v"] for v in variantes if not v.get("vacio")), None)
    if defecto is None:
        return panel_vacio(variantes[0]["titulo"], variantes[0]["vacio"])
    elegida = next(v for v in variantes if v["v"] == defecto)
    return {
        "titulo": elegida["titulo"],
        "subtitulo": "",
        "pie": pie,
        "columnas": elegida["columnas"],
        "filas": elegida["filas"],
        "variantes": variantes,
        "variante_defecto": defecto,
    }


def _info_columnas_campania(ctx, encabezado):
    """Las columnas de una tabla resumen: el rotulo de la primera y una por campaña."""
    columnas = [{"etiqueta": encabezado, "num": False}]
    for campania in ctx.ventana:
        columnas.append({"etiqueta": campania, "num": True})
    return columnas


def _info_cartera(ctx, spec, geo, estacion, porcentual, pie):
    """Un bloque 5.1 / 5.2: produccion por cartera de cultivos de una estacion, apilada por
    campaña, en toneladas o en porcentaje, con su tabla resumen debajo.

    Es el cuadro que JC dibuja en la seccion 5 de su hoja "Agri 1" ("Evolucion de la produccion
    por cartera de cultivos de VERANO"). Se emite con el contrato de la forma `apiladas` del
    tablero, que el navegador ya sabe dibujar: no hace falta una forma nueva.

    Verano e invierno van SEPARADOS porque comparten lote: sumarlos contaria las mismas
    hectareas dos veces (regla de JC, nota `verano-invierno` de _comunes-base-9).
    """
    hechos = ctx.hechos
    declarado = spec["paneles"]["mas-informacion"]["cartera"]
    medida = "produccion_tn"
    nivel = hechos.nivel(geo)
    visibles = set(cultivos_visibles(ctx))
    lista = [c for c in cultivos_con_datos(ctx)
             if hechos.estacion.get(c, "verano") == estacion]
    crudos, totales = {}, [0.0] * len(ctx.ventana)
    for cultivo in lista:
        valores, _ = serie_por_campania(ctx, geo, cultivo, medida, ctx.ventana)
        if all(v is None for v in valores):
            continue
        crudos[cultivo] = valores
        for i, valor in enumerate(valores):
            totales[i] += valor or 0.0
    plantilla = declarado["titulo_porcentual"] if porcentual else declarado["titulo_absoluto"]
    titulo = titulo_literal(plantilla, Estacion=ESTACION_EN_TITULO[estacion],
                            Area=_info_area(ctx, geo),
                            desde=ctx.ventana[0], hasta=ctx.ventana[-1])
    if not crudos:
        return panel_vacio(titulo, "No hay producción informada de estos cultivos.")
    series, filas = [], []
    for cultivo in sorted(crudos, key=pr.clave_alfabetica):
        if cultivo not in visibles:
            continue
        valores = crudos[cultivo]
        if porcentual:
            puntos = [0.0 if v is None or not totales[i] else v / totales[i] * 100
                      for i, v in enumerate(valores)]
            textos = [pr.fmt_pct(v, 1) if v else "S/D" for v in puntos]
        else:
            puntos = [v if v is not None else 0.0 for v in valores]
            textos = [ctx.precision.texto(v, medida, nivel) + " " + UNIDAD[medida]
                      if v is not None else "S/D" for v in valores]
        series.append({"nombre": hechos.cultivo_para_titulo(cultivo),
                       "color": ctx.color_cultivo[cultivo],
                       "puntos": puntos, "textos": textos})
        filas.append({"celdas": [hechos.cultivo_para_titulo(cultivo)] + textos})
    if not series:
        return panel_vacio(titulo, "Ningún cultivo del catálogo tiene datos en esta estación.")
    if porcentual:
        eje = ctx._con_etiquetas(pr.marcas_eje(0, 100), "%", 0, "%")
        subtitulo = declarado["subtitulo_porcentual"]
        total_fila = ["100,0%"] * len(ctx.ventana)
    else:
        eje = ctx.eje(totales, UNIDAD[medida])
        subtitulo = ctx.subtitulo_unidad(UNIDAD[medida])
        total_fila = [ctx.precision.texto(v, medida, nivel) for v in totales]
    return {
        "titulo": titulo,
        "subtitulo": subtitulo,
        "pie": pie,
        "x": [c[2:4] + "/" + c[5:7] for c in ctx.ventana],
        "etiquetas": list(ctx.ventana),
        "series": series,
        "totales": [ctx.precision.texto(v, medida, nivel) + " " + UNIDAD[medida]
                    for v in totales],
        "eje": eje,
        # La tabla resumen DEBAJO del grafico: JC lo pide explicito en su hoja ("Debajo de cada
        # grafico la tabla resumen"). Una fila por cultivo, una columna por campaña, con el
        # total de la estacion primero y marcado.
        "tabla": {"columnas": _info_columnas_campania(ctx,
                                                      declarado["encabezado_primera_columna"]),
                  "filas": [{"celdas": ["Total " + ESTACION_EN_TITULO[estacion].lower()]
                             + total_fila, "actual": True}] + filas},
    }


def _info_prod_rendimiento(ctx, spec, geo, cultivo, pie):
    """El bloque 5.3: produccion (barras) y rendimiento (linea), para UN cultivo.

    "Muestra el impacto del Rendimiento", escribe JC al lado de su grafico. Son dos unidades
    distintas, asi que van dos ejes rotulados: la regla de siempre (nunca dos escalas sobre el
    mismo eje).
    """
    declarado = spec["paneles"]["mas-informacion"]["produccion_rendimiento"]
    nivel = ctx.hechos.nivel(geo)
    produccion, _ = serie_por_campania(ctx, geo, cultivo, "produccion_tn", ctx.ventana)
    rendimiento, _ = serie_por_campania(ctx, geo, cultivo, "rendimiento_kg_ha", ctx.ventana)
    titulo = titulo_literal(declarado["titulo"],
                            Cultivo=ctx.hechos.cultivo_para_titulo(cultivo),
                            Area=_info_area(ctx, geo),
                            desde=ctx.ventana[0], hasta=ctx.ventana[-1])
    if all(v is None for v in produccion) and all(v is None for v in rendimiento):
        return panel_vacio(titulo, "No hay datos de este cultivo en esta área.")

    def textos_de(valores, medida):
        return [ctx.precision.texto(v, medida, nivel) + " " + UNIDAD[medida]
                if v is not None else "S/D" for v in valores]

    return {
        "titulo": titulo,
        "subtitulo": "",
        "pie": pie,
        "x": [c[2:4] + "/" + c[5:7] for c in ctx.ventana],
        "etiquetas": list(ctx.ventana),
        # El contrato de la forma `combo` del tablero: una serie de BARRAS y una de LINEA,
        # cada una con su eje. No es una lista `series` generica.
        "barras": {"nombre": ETIQUETA_VARIABLE["produccion_tn"],
                   "color": ctx.colores.solido("produccion_tn"),
                   "puntos": list(produccion),
                   "textos": textos_de(produccion, "produccion_tn")},
        "linea": {"nombre": ETIQUETA_VARIABLE["rendimiento_kg_ha"],
                  "color": ctx.colores.solido("rendimiento_kg_ha"),
                  "puntos": list(rendimiento),
                  "textos": textos_de(rendimiento, "rendimiento_kg_ha")},
        "eje": ctx.eje([v for v in produccion if v is not None], UNIDAD["produccion_tn"]),
        "eje2": ctx.eje([v for v in rendimiento if v is not None],
                        UNIDAD["rendimiento_kg_ha"]),
        "tabla": {"columnas": _info_columnas_campania(
            ctx, declarado["encabezado_primera_columna"]), "filas": [
                {"celdas": [ETIQUETA_VARIABLE["produccion_tn"]]
                 + [ctx.precision.texto(v, "produccion_tn", nivel) for v in produccion]},
                {"celdas": [ETIQUETA_VARIABLE["rendimiento_kg_ha"]]
                 + [ctx.precision.texto(v, "rendimiento_kg_ha", nivel) for v in rendimiento]},
        ]},
    }


def _info_rankings(ctx, spec, pie):
    """El bloque 5.4: los rankings por departamento. SOLO a nivel provincial, que es como lo
    acota JC: "RANKINGS POR DEPARTAMENTO - ESTO SOLO EN EL AREA PROVINCIAL".

    Sale como UNA seccion con sus tres tablas adentro, no como tres bloques sueltos (Francisco,
    2-oct-2026). Es como las lista JC -un titulo de seccion y debajo sus tres variables- y es lo
    que se quiere leer: las tres miran el mismo recorte (los departamentos de la campaña) por
    tres variables distintas, y una al lado de la otra se ve de un vistazo que departamento
    manda en superficie pero no en rendimiento. Apiladas eran tres pantallas de scroll que no
    se podian comparar.
    """
    declarado = spec["paneles"]["mas-informacion"]["rankings"]
    campania = ctx.campania_defecto
    cultivos = cultivos_con_datos(ctx)
    tablas = []
    for medida in declarado["medidas"]:
        filas = []
        for geo in ctx.hechos.deptos:
            valor = medida_provincial(ctx, campania, cultivos, medida, [geo])
            if valor is not None:
                filas.append((valor, ctx.hechos.nombre[geo]))
        if not filas:
            continue
        filas.sort(key=lambda f: (-f[0], pr.clave_alfabetica(f[1])))
        tablas.append({
            "titulo": titulo_literal(declarado["titulo_tabla"],
                                     Variable=ETIQUETA_VARIABLE[medida]),
            # Sin subtitulo de unidad: con tres tablas en fila cada renglon que se agrega se
            # paga por tres, y la unidad ya viaja en el encabezado de la columna.
            "columnas": [{"etiqueta": "Puesto", "num": False},
                         {"etiqueta": "Departamento", "num": False},
                         # La abreviatura de JC ("Sup. cosechada (ha)"), la misma que usa el
                         # ranking del tablero: dice la variable Y la unidad en un renglon.
                         {"etiqueta": ETIQUETA_COLUMNA[medida], "num": True}],
            "filas": [{"celdas": [str(i + 1) + "\u00b0", nombre,
                                  ctx.precision.texto(valor, medida, "departamento")]}
                      for i, (valor, nombre) in enumerate(filas)],
        })
    if not tablas:
        return None
    # La cita de fuente va UNA sola vez, al pie de la seccion: es la misma para las tres.
    return {"titulo": titulo_literal(declarado["titulo"], campania=campania),
            "pie": pie, "tablas": tablas}


def _info_area(ctx, geo):
    """Como se nombra el area en los titulos de la seccion 5."""
    if geo == "provincia":
        return "Total"
    return "Departamento " + ctx.hechos.nombre[geo]


def capa_mas_informacion(ctx, spec, pie):
    """La seccion 5 de la maqueta de JC, por area geografica.

    Que es: "Se refiere a la ampliacion de graficos y datos, tanto provinciales como
    departamentales. NO CONTIENE OPCIONES DE SELECCION, ES ESTATICO". Cuatro bloques:
    5.1 cartera de verano (en tn y en %), 5.2 lo mismo de invierno, 5.3 el impacto del
    rendimiento del cultivo elegido y 5.4 los rankings por departamento, que van SOLO en el
    area provincial.

    Por que en archivos aparte, uno por area: es contenido que solo se mira cuando se abre el
    popup y meterlo en el payload del tablero lo haria pesar de mas para todos. Mismo criterio
    que la capa departamental y que el panel de precios.
    """
    declarado = spec["paneles"]["mas-informacion"]
    capa = {}
    for geo in ["provincia"] + list(ctx.hechos.deptos):
        bloques = []
        # 5.1 y 5.2 solo si el spec los declara: la revision de JC del 16-oct-2026 los saco
        # ("ELIMINEMOS la 'cartera de cultivos'"); el constructor queda para cuando vuelvan.
        for estacion in (["verano", "invierno"] if declarado.get("cartera") else []):
            bloques.append({"id": estacion + "-tn", "forma": "apiladas",
                            "panel": _info_cartera(ctx, spec, geo, estacion, False, pie)})
            bloques.append({"id": estacion + "-pct", "forma": "apiladas",
                            "panel": _info_cartera(ctx, spec, geo, estacion, True, pie)})
        # El 5.3 es el UNICO bloque que depende de la seleccion de la pagina (el cultivo
        # vigente) y no de la clave del archivo. Va en `por_valor`, que es el mecanismo
        # generico: el navegador mira el filtro que se le nombra y dibuja los bloques de ese
        # valor. El resto es igual siempre, como pide JC ("ES ESTATICO").
        por_cultivo = {}
        for cultivo in cultivos_visibles(ctx):
            por_cultivo[cultivo] = [
                {"id": "prod-rendimiento", "forma": "combo",
                 "panel": _info_prod_rendimiento(ctx, spec, geo, cultivo, pie)}]
        capa[geo] = {
            "nombre": _info_area(ctx, geo),
            "bloques": bloques,
            "por_valor": {"filtro": "cultivo", "bloques": por_cultivo},
            # Los rankings son provinciales por regla de JC: en un departamento no se dibujan.
            # Y solo si el spec los declara (tambien salieron el 16-oct-2026: "NO REITERAR...
            # el Ranking", que ahora se elige por variable en el tablero).
            "rankings": (_info_rankings(ctx, spec, pie)
                         if geo == "provincia" and declarado.get("rankings") else None),
        }
    return capa


def construir_tablero_cultivos(ctx, spec):
    """El tablero del mockup Modelo 2 de JC, LITERAL (tercera tanda del 10-ago-2026,
    reconstruido de cero tras el rechazo del commit 41df326): tarjeta de contexto, KPIs sin
    variacion, mapa grande sin titulo propio, evolucion con eje "Millones" visible, anillo
    de participacion, tabla de datos en dos bloques y ranking de sup. sembrada en tabla.
    Titulos calcados del mockup (titulos_del_tablero_literales)."""
    hechos = ctx.hechos
    cultivos = cultivos_visibles(ctx)
    variables = spec["paneles"]["mapa"]["variables"]
    # Chips con el nombre que usa JC en el mockup ("Soja", no "Soja total") y "Todos" al FINAL
    # (formato_v1.selectores.cultivo). Universo visible = catalogo de JC ∩ con datos en la
    # ventana (cultivos_visibles): Lenteja y Alpiste tienen datos pero no chip. Sus datos
    # siguen adentro de los agregados ("Todos", anillo), que salen de cultivos_con_datos.
    etiquetas = {c: hechos.cultivo_para_titulo(c) for c in cultivos}
    etiquetas[TODOS] = "Todos"
    # El selector de cultivo del tablero es la grilla de cajitas de la captura del 10-ago
    # (zona `selector`, la declara el spec): icono B&W + nombre, color en el elegido, "Todos"
    # en caja grande. La asignacion de iconos vive en site/iconos-cultivo.yaml.
    opciones_cultivo = con_iconos_de_cultivo(ctx, opciones(cultivos + [TODOS], etiquetas))
    opciones_cultivo[-1]["grande"] = True   # "Todos" va en la caja grande a la derecha
    tablero = tablero_base(ctx, spec, [
        {"id": "cultivo", "etiqueta": "Cultivo",
         "zona": spec["selectores"]["cultivo"].get("zona", "barra"),
         "opciones": opciones_cultivo,
         "defecto": spec["selectores"]["cultivo"]["default"]},
        filtro_campania(ctx),
        # El toggle vive DENTRO del panel del mapa. Lleva el rotulo CORTO de cada variable
        # (ETIQUETA_CORTA) y el largo viaja igual en el `title` del boton.
        {"id": "variable", "etiqueta": "Variable", "zona": "panel", "panel": "mapa",
         "opciones": [{"v": v, "t": ETIQUETA_VARIABLE[v], "corto": ETIQUETA_CORTA[v]}
                      for v in variables],
         "defecto": variables[0]},
    ])
    tablero["particion"] = "cultivo"
    pie = ctx.pie(spec)
    # El anillo no depende del cultivo elegido: se calcula una vez por campaña.
    anillos = {c: panel_anillo_participacion(ctx, spec, c, pie) for c in ctx.ventana}
    for cultivo in cultivos + [TODOS]:
        todos = cultivo == TODOS
        lista = cultivos_del_filtro(ctx, cultivo)
        nombre_contexto = "Todos los cultivos" if todos else etiquetas[cultivo]
        for campania in ctx.ventana:
            tendencia = panel_tendencia_cosecha_produccion(ctx, spec, campania, lista, todos,
                                                           pie, nombre_contexto)
            tabla = panel_tabla_datos_cultivos(ctx, spec, campania, lista, todos, pie,
                                               cultivo_titulo=nombre_contexto)
            top = panel_top_cultivos(ctx, spec, campania, lista, todos, pie,
                                     nombre_contexto)
            kpis = indicadores_cultivos(ctx, spec, campania, lista, todos)
            # La tarjeta de contexto del mockup: QUE se esta viendo, escrito y no tacito
            # (formato_v1.parametros_explicitos). Con el icono del cultivo en COLOR, como en
            # la captura del 10-ago; "Todos" no tiene icono y la tarjeta lo esconde.
            icono_contexto = None if todos else iconos_de_cultivo(ctx, cultivo)[1]
            contexto = {"nombre": nombre_contexto, "detalle": "Campaña " + campania,
                        "icono": icono_contexto}
            for variable in variables:
                tablero["combos"]["|".join([cultivo, campania, variable])] = {
                    "contexto": contexto,
                    "kpis": kpis,
                    # "Más información" muestra los datos ESPECIFICOS del cultivo (revision de
                    # JC del 16-oct-2026): con "Todos" no hay ninguno y el boton se esconde.
                    "mas_informacion": not todos,
                    "paneles": {
                        "mapa": panel_mapa_cultivos(ctx, spec, campania, lista, variable,
                                                    pie, todos),
                        "tendencia": tendencia,
                        "anillo": anillos[campania],
                        "tabla-datos": tabla,
                        "top": top,
                    },
                }
    tablero["capa_departamental"] = capa_departamental_cultivos(ctx, spec, cultivos, etiquetas,
                                                                pie)
    # El popup "Mas informacion": la seccion 5 de la hoja "Agri 1". Su capa se parte por
    # AREA, que es lo unico que sigue de la pagina ademas del cultivo del bloque 5.3.
    tablero["capa_informacion_por"] = "area"
    tablero["capa_informacion"] = capa_mas_informacion(ctx, spec, pie)
    return tablero


def capa_departamental_cultivos(ctx, spec, cultivos, etiquetas, pie):
    """Los mismos cuadros del tablero, pero con los datos de UN departamento.

    Francisco, 30-sep-2026: "cuando clickee el departamento, quiero que en la misma vista
    vayan cambiando los datos". Es la hoja "Agri 1 Dto" de la maqueta de JC, que es el MISMO
    tablero con otro recorte geografico ("Idem Agri 1 PERO CON DATOS DE CADA DEPARTAMENTO,
    salvo los datos de los RANKINGS").

    Por que va en una CAPA APARTE y no como un filtro mas de la clave del combo: el mapa es el
    52% del payload del tablero y NO cambia con el departamento (siempre es la provincia
    entera, pintada por cultivo/campaña/variable), y el ranking tampoco cambia (regla de JC).
    Meter el departamento en la clave multiplicaria por 28 justamente lo que no varia. Aca se
    escribe solo lo que cambia -KPIs, contexto, tendencia, anillo y tabla-, sin la variable
    (ninguno de esos cuadros depende de ella: el unico que la mira es el mapa), y el navegador
    lo superpone sobre el combo provincial que ya tiene.

    Un archivo por departamento, que el navegador baja recien cuando se lo clickea.
    """
    hechos = ctx.hechos
    capa = {}
    for geo in hechos.deptos:
        nombre = hechos.nombre[geo]
        combos = {}
        for cultivo in cultivos + [TODOS]:
            todos = cultivo == TODOS
            lista = cultivos_del_filtro(ctx, cultivo)
            nombre_contexto = "Todos los cultivos" if todos else etiquetas[cultivo]
            icono_contexto = None if todos else iconos_de_cultivo(ctx, cultivo)[1]
            for campania in ctx.ventana:
                combos["|".join([cultivo, campania])] = {
                    # La tarjeta de contexto dice DONDE se esta parado, no solo que cultivo:
                    # con un departamento elegido el numero de al lado ya no es el provincial
                    # (formato_v1.parametros_explicitos).
                    "contexto": {"nombre": nombre_contexto,
                                 "detalle": "Campaña %s · %s" % (campania, nombre),
                                 "icono": icono_contexto},
                    "kpis": indicadores_cultivos(ctx, spec, campania, lista, todos, [geo]),
                    "paneles": {
                        "tendencia": panel_tendencia_cosecha_produccion(
                            ctx, spec, campania, lista, todos, pie, nombre_contexto,
                            [geo], nombre),
                        "anillo": panel_anillo_participacion(ctx, spec, campania, pie,
                                                             [geo], nombre),
                        "tabla-datos": panel_tabla_datos_cultivos(
                            ctx, spec, campania, lista, todos, pie, [geo],
                            cultivo_titulo=nombre_contexto, area=nombre),
                    },
                }
        capa[geo] = {"nombre": nombre, "combos": combos,
                     # Las combinaciones que EXISTEN en este departamento: es lo que le permite
                     # al navegador apagar los cultivos sin datos ahi sin bajar nada mas
                     # (regla de JC: "si no hay datos para garbanzo en departamento Alberdi,
                     # QUE NO PUEDA PONERSE ACTIVO").
                     "claves": sorted(k for k, v in combos.items()
                                      if not v["paneles"]["tendencia"].get("vacio"))}
    return capa


# --------------------------------------------------------------------------
# Tablero de la base 85 (movimientos de hacienda)
# --------------------------------------------------------------------------
def indicadores_hacienda(ctx, spec, recorte, anio):
    hechos = ctx.hechos
    previo = anio - 1 if (anio - 1) in ctx.anios_cerrados else None

    def anual(medida, cual, cuando):
        return hechos.total_anual(cual, cuando, "Total", medida) if cuando else None

    def carga(cual, cuando):
        cabezas = anual("cabezas", cual, cuando)
        documentos = anual("documentos", cual, cuando)
        if not cabezas or not documentos:
            return None
        return cabezas / documentos

    entero = lambda v: (pr.fmt_numero(v, 0), "")
    salida = [
        indicador("Cabezas movidas", anual("cabezas", recorte, anio), "cabezas", "cabezas",
                  anual("cabezas", recorte, previo), previo),
        indicador("Documentos (DTE)", anual("documentos", recorte, anio), "dte", "documentos",
                  anual("documentos", recorte, previo), previo, formato=entero),
        indicador("Cabezas por documento", carga(recorte, anio), "cabezas", "cabezas",
                  carga(recorte, previo), previo,
                  formato=lambda v: (pr.fmt_numero(v, 1), "")),
    ]
    # El cuarto indicador es siempre el contrapunto del recorte elegido: si se esta mirando lo
    # que sale, interesa cuanto entra. JC separa los dos universos y nunca los suma.
    contra = spec["indicadores"]["contrapunto"][recorte]
    salida.append(indicador(contra["etiqueta"], anual("cabezas", contra["recorte"], anio),
                            "cabezas", "cabezas",
                            anual("cabezas", contra["recorte"], previo), previo))
    return salida


def panel_anillo_hacienda(ctx, spec, recorte, anio, pie):
    hechos = ctx.hechos
    partes = []
    for categoria in ctx.categorias:
        valor = hechos.total_anual(recorte, anio, categoria, "cabezas")
        if valor:
            partes.append((categoria, valor))
    if not partes:
        return panel_vacio(spec["paneles"]["anillo"]["titulo"],
                           "La fuente no abre este universo por categoría en el año elegido.")
    total = sum(v for _, v in partes)
    partes.sort(key=lambda t: (-t[1], pr.clave_alfabetica(t[0])))
    centro, prefijo = pr.fmt_compacto(total)
    return {
        "titulo": spec["paneles"]["anillo"]["titulo"],
        "subtitulo": ctx.subtitulo_unidad("cabezas"),
        "pie": pie,
        "centro": centro,
        "centro_unidad": (prefijo + " cabezas").strip(),
        "centro_nota": "suma de las categorías",
        "porciones": [{"n": categoria, "v": valor,
                       "t": ctx.texto(valor) + " cabezas",
                       "pct": pr.fmt_pct(valor / total * 100, 1),
                       "color": ctx.color_categoria[categoria]}
                      for categoria, valor in partes],
        "nota": nota_total_vs_categorias(ctx, "categoria"),
    }


def panel_mapa_hacienda(ctx, spec, recorte, anio, medida, pie):
    hechos = ctx.hechos
    nombres_mapa = dict(hechos.nombre)
    deptos, con_dato = [], []
    for geo in hechos.deptos:
        valor = hechos.total_depto(recorte, anio, geo, "Total", medida)
        deptos.append({"id": geo, "nombre": nombres_mapa[geo], "v": valor})
        if valor is not None:
            con_dato.append(valor)
    if not con_dato:
        return panel_vacio(spec["paneles"]["mapa"]["titulo"],
                           "Este universo no se abre por departamento de origen.")
    escala = pr.quintiles(con_dato)
    rampa = ctx.colores.rampa(medida)
    for fila in deptos:
        if fila["v"] is None:
            fila["color"] = ctx.colores.sin_dato
        else:
            fila["color"] = rampa[min(pr.clase_de(fila["v"], escala["cortes"]), len(rampa)) - 1]
        fila["t"] = ctx.texto(fila["v"]) if fila["v"] is not None else "S/D"
    total = hechos.total_anual(recorte, anio, "Total", medida)
    return {
        "titulo": spec["paneles"]["mapa"]["titulo"],
        "subtitulo": ctx.subtitulo_unidad(hac.UNIDAD[medida]),
        "pie": pie,
        "geojson": GEOJSON,
        "rotulos": bool(spec["paneles"]["mapa"].get("rotulos_departamento")),
        "aspecto": aspecto_mapa(), "relacion": relacion_mapa(),
        "deptos": deptos,
        "unidad": hac.UNIDAD[medida],
        "escala": escala_del_panel_mapa(ctx, deptos, escala, rampa, hac.UNIDAD[medida]),
        "total": ("Total provincial: %s %s" % (ctx.texto(total), hac.UNIDAD[medida]))
                 if total is not None else "Total provincial: sin dato",
    }


def panel_tendencia_hacienda(ctx, spec, recorte, anio, pie):
    """Los 12 meses del año elegido, con el año anterior de fondo para comparar.

    Antes eran los totales anuales: la base 85 tiene cuatro años cerrados, la linea salia con
    cuatro puntos y practicamente plana, y el panel no contaba nada. Mes a mes si se ve algo que
    el negocio conoce y busca: la hacienda se mueve por temporada. Es ademas lo que pide JC en su
    hoja Modelo Analisis (f45, "MENSUALIZAR LOS MISMOS CUADROS PARA ESTABLECER ESTACIONALIDAD"),
    y por eso el enlace de este panel va a la vista de estacionalidad y no a la de evolucion.

    Los 53 meses NO se apilan en una sola linea corrida: asi el patron estacional se pierde
    adentro de la tendencia (mismo criterio que 85-estacionalidad-mensual).
    """
    hechos = ctx.hechos
    meses = range(1, 13)
    puntos = [hechos.total_mes(recorte, anio, m, "Total", "cabezas") for m in meses]
    if not [p for p in puntos if p is not None]:
        return panel_vacio(spec["paneles"]["tendencia"]["titulo"],
                           "No hay serie mensual para este universo.")

    previo = anio - 1
    referencia = None
    if previo in ctx.anios:
        valores = [hechos.total_mes(recorte, previo, m, "Total", "cabezas") for m in meses]
        if [v for v in valores if v is not None]:
            referencia = {"nombre": str(previo), "puntos": valores,
                          "textos": [ctx.texto(v) + " cabezas" if v is not None else "S/D"
                                     for v in valores]}

    todos = [p for p in puntos if p is not None]
    base = ctx.subtitulo_unidad("cabezas")
    subtitulo = base
    if referencia:
        todos = todos + [v for v in referencia["puntos"] if v is not None]
        # La linea gris punteada se explica aca y no en una leyenda: el panel es chico y el
        # subtitulo ya ocupa su renglon. Sigue nombrando la unidad, que es lo que exige el
        # protocolo.
        subtitulo = subtitulo + " · punteado: " + referencia["nombre"]
    eje = ctx.eje(todos, "cabezas")
    return {
        "titulo": spec["paneles"]["tendencia"]["titulo"],
        "subtitulo": subtitulo,
        # Con una comparacion explicita encima, la linea de referencia se apaga (dos punteados
        # no se distinguen) y el subtitulo no puede seguir nombrandola. Este es el mismo
        # subtitulo sin esa frase; lo elige el navegador, no lo escribe.
        "subtitulo_comparado": base,
        "pie": pie,
        "x": list(MESES_CORTOS),
        "puntos": puntos,
        "textos": [ctx.texto(p) + " cabezas" if p is not None else "S/D" for p in puntos],
        "etiquetas": [m + " " + str(anio) for m in MESES_CORTOS],
        # El selector de la barra verde elige el AÑO, y el panel entero ya es ese año: no hay un
        # punto que marcar sobre la serie como pasaba con la serie anual.
        "actual": None,
        "nombre": str(anio),
        # Como se llama esta linea en la leyenda cuando el zoom le pone otra al lado. Sin
        # comparacion el cuadro tiene una sola serie y no dibuja leyenda.
        "medida_nombre": hac.ETIQUETA_MEDIDA["cabezas"],
        "referencia": referencia,
        "color": ctx.theme["colores"]["primario_medio"],
        # Segundo verde del theme para la serie comparada: este cuadro no pinta por rampa de
        # variable (su linea es cromo del tema), asi que su comparacion tampoco.
        "color_comp": ctx.theme["colores"]["primario"],
        "eje": eje,
        "medidas_extra": medidas_extra_hacienda(ctx, spec, recorte, anio, meses, eje),
    }


def medidas_extra_hacienda(ctx, spec, recorte, anio, meses, eje):
    """La segunda medida que este cuadro ofrece en el zoom: los DTE emitidos mes a mes.

    Un documento no es una cabeza -son dos tipos de variable distintos, con rampa propia cada
    uno en el protocolo- asi que van con dos ejes y cada uno con su unidad rotulada (regla 3
    de JC). Nunca se suman ni se combinan en un numero: son dos lineas, y punto.

    Es lo unico que hay que agregar al payload para el cruce de medidas de esta base: el otro
    cruce, el de dos anios, ya viaja en las combinaciones.
    """
    comparacion = (spec["paneles"]["tendencia"].get("comparacion") or {})
    pedidas = (comparacion.get("medidas") or {}).get("opciones") or []
    salida = []
    for opcion in pedidas:
        medida = opcion["v"]
        puntos = [ctx.hechos.total_mes(recorte, anio, m, "Total", medida) for m in meses]
        limpios = [p for p in puntos if p is not None]
        if not limpios:
            continue
        unidad = h_unidad_texto(medida)
        salida.append(medida_extra(
            ctx, medida, hac.ETIQUETA_MEDIDA[medida], puntos,
            [ctx.texto(p) + " " + unidad if p is not None else "S/D" for p in puntos],
            eje2=ctx.eje_secundario(limpios, hac.UNIDAD[medida],
                                    len(eje["etiquetas"]) - 1)))
    return salida


def panel_top_hacienda(ctx, spec, recorte, anio, pie):
    hechos = ctx.hechos
    cuantos = spec["paneles"]["top"]["cuantos"]
    filas = []
    for geo in hechos.deptos_con_movimiento(recorte):
        valor = hechos.total_depto(recorte, anio, geo, "Total", "cabezas")
        if valor:
            filas.append((geo, hechos.nombre[geo], valor))
    if not filas:
        return panel_vacio(spec["paneles"]["top"]["titulo"],
                           "Este universo no se abre por departamento de origen.")
    ordenados = ordenar_desc(filas)[:cuantos]
    tope = ordenados[0][2]
    total = hechos.total_anual(recorte, anio, "Total", "cabezas")
    return {
        "titulo": spec["paneles"]["top"]["titulo"],
        "subtitulo": ctx.subtitulo_unidad("cabezas"),
        "pie": pie,
        "barras": [{"n": nombre, "t": ctx.texto(valor),
                    "pct": (valor / tope * 100.0) if tope else 0.0,
                    "participacion": participacion_texto(valor, total)}
                   for _, nombre, valor in ordenados],
    }


def construir_tablero_hacienda(ctx, spec):
    recortes = spec["recortes"]
    medidas = spec["paneles"]["mapa"]["medidas"]
    tablero = tablero_base(ctx, spec, [
        {"id": "recorte", "etiqueta": "Universo", "zona": "barra",
         "opciones": opciones(recortes, ctx.etiqueta_universo), "defecto": recortes[0]},
        h_filtro_anio(ctx),
        {"id": "medida", "etiqueta": "Medida", "zona": "panel", "panel": "mapa",
         "opciones": opciones(medidas, {"cabezas": "Cabezas", "documentos": "Documentos"}),
         "defecto": medidas[0]},
    ])
    pie = ctx.pie(spec)
    for recorte in recortes:
        for anio in ctx.anios_cerrados:
            anillo = panel_anillo_hacienda(ctx, spec, recorte, anio, pie)
            tendencia = panel_tendencia_hacienda(ctx, spec, recorte, anio, pie)
            top = panel_top_hacienda(ctx, spec, recorte, anio, pie)
            kpis = indicadores_hacienda(ctx, spec, recorte, anio)
            for medida in medidas:
                tablero["combos"]["|".join([recorte, str(anio), medida])] = {
                    "kpis": kpis,
                    "paneles": {
                        "anillo": anillo,
                        "mapa": panel_mapa_hacienda(ctx, spec, recorte, anio, medida, pie),
                        "tendencia": tendencia,
                        "top": top,
                    },
                }
    return tablero


def tablero_base(ctx, spec, filtros):
    return {
        "slug": spec["slug_vista"],
        "tipo": "tablero",
        "template": "tablero.html",
        "titulo": spec["titulo"],
        "subtitulo_pagina": limpiar(spec["subtitulo"]),
        "filtros": filtros,
        "combos": {},
        "seccion": spec["seccion"],
        "paneles": spec["paneles"],
        # Las notas metodologicas del tablero. Hasta ahora solo las vistas las llevaban; el
        # tablero las necesita desde que una seccion puede tener una pestaña "Metodología",
        # que no es otra pagina sino un ancla al pie de esta (asi lo enlaza JC en su Excel).
        # `getattr` porque no todos los contextos saben componerlas: los que no, no tienen
        # seccion con esa pestaña y el bloque simplemente no se dibuja.
        "notas": (ctx.notas_de(spec) if hasattr(ctx, "notas_de") else []),
        "publicable": True,
        "reservada": False,
        "spec": spec,
    }


# ==========================================================================
# Base 48 · stock bovino
# ==========================================================================
class ContextoStock:
    """El mismo papel que `Contexto`, para la base 48. Misma interfaz publica."""

    def __init__(self, hechos):
        self.protocolo = pr.cargar_protocolo()
        self.comunes = pr.cargar_comunes(48)
        self.theme = pr.cargar_theme()
        self.navegacion = pr.cargar_yaml(os.path.join(DIR_SITE, "navegacion.yaml"))
        self.hechos = hechos
        self.colores = pr.Colores(self.protocolo, self.comunes, self.theme)

        ventana = self.comunes["tiempo"]["ventana_anios"]
        self.anios = [a for a in hechos.anios
                      if ventana["desde"] <= a <= ventana["hasta"]]
        # El stock es una foto al cierre del anio: no hay anio en curso que recortar, asi que
        # todos los anios son comparables entre si (a diferencia de la base 85).
        self.anio_defecto = self.anios[-1] if self.anios else None

        cat = self.comunes["categorias"]
        self.categorias = [c for c in cat["orden"] if c in hechos.categorias]
        self.agregado = cat["agregado"]
        self.color_categoria = self.colores.por_categoria(self.categorias)

        self.zonas = self.comunes["zonas"]["orden"]
        self.zona_de = {}
        for zona, deptos in self.comunes["zonas"]["departamentos"].items():
            for nombre in deptos:
                self.zona_de[nombre] = zona
        self.color_zona = self.colores.por_categoria(self.zonas)
        self._verificar_zonas()

        self.relaciones = self.comunes["relaciones"]

    def _verificar_zonas(self):
        """Las seis zonas de JC tienen que cubrir los 27 departamentos, sin sobras.

        Lo pide el propio spec (`zonas.verificacion`): si faltara uno, el anillo de
        participacion no cerraria en 100% y no habria forma de darse cuenta mirandolo.
        """
        nombres = {self.hechos.nombre[g] for g in self.hechos.deptos}
        declarados = set(self.zona_de)
        faltan, sobran = sorted(nombres - declarados), sorted(declarados - nombres)
        if faltan or sobran:
            raise pr.ErrorDeProtocolo(
                "La zonificacion de _comunes-base-48 no cierra contra dim_geo. "
                "Sin zona: %s. Declarados que no existen: %s" % (faltan, sobran))

    # -- textos ---------------------------------------------------------
    def pie(self, spec):
        esperado = ((spec.get("fuente") or self.comunes.get("fuente") or {})
                    .get("organismo_esperado"))
        reales = sorted(self.hechos.fuentes)
        if esperado and reales != [esperado]:
            raise pr.ErrorDeProtocolo(
                "%s espera fuente %r y el mart trae %r" % (spec["slug_vista"], esperado, reales))
        return pr.pie_de_fuente(self.protocolo, reales, None)

    def subtitulo_unidad(self, unidad, categoria=None):
        texto = pr.subtitulo_por_unidad(self.protocolo, unidad)
        if categoria and categoria != self.agregado:
            return "%s - categoría: %s" % (texto, pr.minuscula_inicial(categoria))
        return texto

    # -- numeros ---------------------------------------------------------
    def texto(self, valor):
        """Cabezas: conteo exacto, sin redondear. Igual criterio que la base 85."""
        return pr.fmt_numero(valor, 0)

    def eje(self, valores, unidad):
        limpios = [v for v in valores if v is not None]
        marcas = pr.marcas_eje(min(limpios + [0.0]), max(limpios + [0.0]))
        etiquetas = {clave_js(m): pr.fmt_numero(m, 0) for m in marcas["marcas"]}
        return {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
                "etiquetas": etiquetas, "nombre": stk.NOMBRE_EJE[unidad]}


class ContextoStockEspecie(ContextoStock):
    """El contexto de stock de las OTRAS especies de ganaderia (maqueta del 9-oct-2026).

    Misma interfaz que `ContextoStock` -los cuadros de bovinos se reusan tal cual- y todo lo
    propio de la especie sale de su `_comunes-stock-<especie>.yaml`: los marts, el orden de
    las categorias (el de JC, que no es el alfabetico), la ventana de anios y la fuente.

    Dos listas de anios que no hay que confundir:
    - `anios`: la SERIE provincial, que dibujan los graficos de evolucion (ovinos desde 2008).
    - `anios_filtro`: los anios con detalle por DEPARTAMENTO, que son los del selector de
      periodo, el mapa y la tabla por departamento. En ovinos, caprinos y bubalinos es uno
      solo (2025): la base por departamento es la foto de ese anio.
    """

    def __init__(self, con, familia):
        self.protocolo = pr.cargar_protocolo()
        self.comunes = pr.cargar_comunes(familia)
        self.theme = pr.cargar_theme()
        self.navegacion = pr.cargar_yaml(os.path.join(DIR_SITE, "navegacion.yaml"))
        cat = self.comunes["categorias"]
        self.agregado = cat.get("agregado", "Total")
        self.hechos = stk.StockEspecie(con, self.comunes["marts"], self.agregado)
        self.colores = pr.Colores(self.protocolo, self.comunes, self.theme)

        ventana = self.comunes["tiempo"]["ventana_anios"]
        dentro = lambda a: ventana["desde"] <= a <= ventana["hasta"]
        self.anios = [a for a in self.hechos.anios if dentro(a)]
        self.anios_filtro = [a for a in self.hechos.anios_depto if dentro(a)]
        if not self.anios_filtro:
            raise pr.ErrorDeProtocolo(
                "%s no tiene ningun anio con detalle por departamento dentro de su ventana"
                % familia)
        self.anio_defecto = self.anios_filtro[-1]

        self.orden_tabla = {"serie": cat["orden"],
                            "departamentos": cat.get("orden_departamentos") or cat["orden"],
                            "estratos": cat.get("orden_estratos") or cat["orden"]}
        self.categorias_de = {"serie": self.hechos.categorias,
                              "departamentos": self.hechos.categorias_depto,
                              "estratos": self.hechos.categorias_estrato}
        # Las categorias de los chips y de los colores son las de la SERIE, en el orden de JC.
        self.categorias = [c for c in cat["orden"] if c in self.hechos.categorias]
        self.color_categoria = self.colores.por_categoria(
            self.categorias + [c for c in self.orden_tabla["estratos"]
                               if c not in self.categorias],
            respetar_orden=True)
        self.relaciones = {}
        # La venta a faena (Siocarnes), si la especie la muestra en su pagina de stock.
        faena = self.comunes.get("faena")
        self.faena = (com.Comercializacion(con, faena["mart"], faena.get("prefijo"))
                      if faena else None)
        # Otra base de stock contra la que se compara (vacunacion contra stock bovino).
        otra = self.comunes.get("comparar_con")
        self.comparado = stk.StockEspecie(con, otra["marts"]) if otra else None


def anios_de_la_pagina(ctx, spec):
    """Los anios del selector de periodo de un tablero de stock.

    Por defecto, los del detalle por departamento. Una pagina de ESTRATOS (`periodo: estrato`)
    usa los de la base por estrato, que en porcinos es solo 2025 aunque el stock por
    departamento venga desde 2017: ofrecer 2017 seria ofrecer una pagina vacia.
    """
    base = getattr(ctx, "anios_filtro", ctx.anios)
    if spec.get("periodo") == "estrato":
        return [a for a in base if ctx.hechos.estratos(a)]
    return base


def s_filtro_anio(ctx, anios=None):
    anios = anios or getattr(ctx, "anios_filtro", ctx.anios)
    defecto = ctx.anio_defecto if ctx.anio_defecto in anios else anios[-1]
    return {"id": "anio", "etiqueta": "Año", "zona": "periodo",
            "opciones": [{"v": str(a), "t": str(a), "corto": str(a)[2:]} for a in anios],
            "defecto": str(defecto)}


def indicadores_stock(ctx, spec, anio, geo=None):
    """La banda de KPIs. Con `geo`, la del departamento elegido en el mapa: los de volumen
    (stock, UP) pasan a ser los del departamento; los que nombran a un departamento (lider,
    mayor suba) siguen siendo provinciales, porque son un ranking (regla de JC en "Agri 1 Dto":
    los rankings no cambian con el departamento)."""
    hechos = ctx.hechos
    previo = anio - 1 if (anio - 1) in ctx.anios else None
    dos_dec = lambda v: (pr.fmt_numero(v, 2), "")
    pct = lambda v: (pr.fmt_numero(v * 100, 1), "%")

    salida = []
    for decl in spec["indicadores"]:
        etiqueta = decl["etiqueta"]
        if "lider" in decl or "variacion_extrema" in decl:
            salida.append(indicador_de_departamento(ctx, decl, anio))
            continue
        if "numerador" in decl:
            # Una relacion entre categorias (pagina Indicadores), de la provincia o del
            # departamento elegido, comparada con el anio anterior.
            valor = _cociente(ctx, anio, geo, decl["numerador"], decl["denominador"])
            anterior = (_cociente(ctx, previo, geo, decl["numerador"], decl["denominador"])
                        if previo else None)
            salida.append(indicador(etiqueta, valor, "", "relacion", anterior, previo,
                                    formato=lambda v: (pr.fmt_numero(v, 2), "")))
            continue
        if decl.get("faena") == "vbp":
            # El VBP de lo vendido a faena en el anio (bubalinos: "VBP (millones $ corr.)"),
            # en millones de pesos corrientes. Sale de la misma cuenta que la tabla de faena.
            vbp = sum(ctx.faena.vbp(anio, c) or 0.0 for c in ctx.faena.categorias)
            salida.append(indicador(etiqueta, vbp / 1e6 if vbp else None, "millones $", "vbp",
                                    None, None, formato=lambda v: ("$ " + pr.fmt_numero(v, 0), "")))
            continue
        if decl.get("origen") == "estrato":
            # Las UP de porcinos y bubalinos: los RENSPA de la base por estrato, sumados.
            medida = decl["medida"]
            if geo:
                valor = hechos.total_estratos_depto(anio, geo, medida)
                anterior = hechos.total_estratos_depto(previo, geo, medida) if previo else None
            else:
                valor = hechos.total_estratos_provincia(anio, medida)
                anterior = hechos.total_estratos_provincia(previo, medida) if previo else None
            salida.append(indicador(etiqueta, valor, decl.get("unidad", "UP"), medida,
                                    anterior, previo,
                                    formato=lambda v: (pr.fmt_numero(v, 0), "")))
            continue
        if "relacion" in decl:
            nombre = decl["relacion"]
            formato = pct if nombre == "participacion_vientres" else dos_dec
            unidad = "" if nombre == "participacion_vientres" else "por vaca"
            salida.append(indicador(
                etiqueta, hechos.relacion(anio, nombre), unidad, nombre,
                hechos.relacion(previo, nombre) if previo else None, previo, formato=formato))
            continue
        # La categoria la fija el spec: el agregado ("Total") en los de volumen, o una
        # categoria que JC dibuja el mismo en su banda ("Terneros vacunados", "Vacas
        # vacunadas" en "GanBov VAC"). No hay selector de categoria que la cambie: un stock
        # nunca se analiza separando categorias (JC, 13-oct-2026).
        cual = decl["categoria"]
        # La MEDIDA la puede declarar el indicador: la base 48 trae cabezas y unidades
        # productivas, y JC muestra las dos como KPI en su hoja "GanBov ST". Por defecto
        # cabezas, que es lo que miraban los tres tableros anteriores.
        medida = decl.get("medida", "cabezas")
        unidad = decl.get("unidad", "cabezas" if medida == "cabezas" else "UP")
        # La cifra ENTERA, como la escribe JC en todas las bandas de ganaderia ("Total
        # vacunado 1.164.191 cab"), no compactada a "1,16 M".
        salida.append(indicador(
            etiqueta, _cab(ctx, anio, cual, medida, geo), unidad, medida,
            _cab(ctx, previo, cual, medida, geo) if previo else None, previo,
            formato=lambda v: (pr.fmt_numero(v, 0), "")))
    return salida


def indicador_de_departamento(ctx, decl, anio):
    """Un KPI que NOMBRA a un departamento: el lider, o el que mas crecio o cayo.

    Son los de la banda de JC en las hojas de cada especie ("Stock Dto Juan F Ibarra 24.849
    cab", "U.P. Dto Figueroa 550", "% Dto Guasayan 29,38 %", "+ increm. Dto Sn Martin +
    177,87%"). El departamento lo decide el dato del anio elegido, nunca una lista escrita: el
    rotulo lleva el slot `{departamento}` y el build lo completa. Un empate se resuelve por
    orden alfabetico, para que el build sea deterministico.

    - `lider: <medida>`: el departamento con mas de esa medida. Con `origen: estrato` la
      medida se cuenta en la base por estrato (los RENSPA). Con `como: participacion` el
      numero es su parte del total provincial, en %.
    - `variacion_extrema: max | min` con `desde: <anio>`: el departamento que mas crecio (o
      cayo) en cabezas totales entre `desde` y el anio elegido, en %.
    """
    hechos = ctx.hechos
    sin_nombre = decl["etiqueta"].replace(" {departamento}", "")
    if "lider" in decl:
        medida = decl["lider"]
        cual = ctx.agregado
        if decl.get("origen") == "estrato":
            def valor_de(g):
                return hechos.total_estratos_depto(anio, g, medida)
        else:
            def valor_de(g):
                return hechos.total_depto(anio, g, cual, medida)
        candidatos = [(valor_de(g), hechos.nombre[g]) for g in hechos.deptos]
        candidatos = [(v, n) for v, n in candidatos if v]
        if not candidatos:
            return indicador(sin_nombre, None, "", medida, None, None)
        valor, nombre = sorted(candidatos,
                               key=lambda t: (-t[0], pr.clave_alfabetica(t[1])))[0]
        etiqueta = decl["etiqueta"].replace("{departamento}", nombre)
        if decl.get("como") == "participacion":
            total = (hechos.total_estratos_provincia(anio, medida)
                     if decl.get("origen") == "estrato"
                     else hechos.total_anual(anio, cual, medida))
            return indicador(etiqueta, valor / total if total else None, "", medida,
                             None, None, formato=lambda v: (pr.fmt_numero(v * 100, 2), "%"))
        unidad = decl.get("unidad", "cab" if medida == "cabezas" else "UP")
        return indicador(etiqueta, valor, unidad, medida, None, None,
                         formato=lambda v: (pr.fmt_numero(v, 0), ""))

    desde = int(decl["desde"])
    cambios = []
    for g in hechos.deptos:
        antes = hechos.total_depto(desde, g, ctx.agregado)
        ahora = hechos.total_depto(anio, g, ctx.agregado)
        if antes and ahora is not None:
            cambios.append((ahora / antes - 1, hechos.nombre[g]))
    if not cambios or anio <= desde:
        return indicador(sin_nombre, None, "", "cabezas", None, None)
    signo = -1 if decl["variacion_extrema"] == "max" else 1
    cambio, nombre = sorted(cambios,
                            key=lambda t: (signo * t[0], pr.clave_alfabetica(t[1])))[0]
    return indicador(decl["etiqueta"].replace("{departamento}", nombre), cambio,
                     "%d-%d" % (desde, anio), "cabezas", None, None,
                     formato=lambda v: (pr.fmt_numero(v * 100, 2, signo=True), "%"))


def panel_mapa_stock(ctx, spec, anio, pie):
    """El mapa de stock: siempre el TOTAL de la especie, nunca una categoria suelta."""
    hechos = ctx.hechos
    categoria = ctx.agregado
    deptos, con_dato = [], []
    for geo in hechos.deptos:
        valor = hechos.total_depto(anio, geo, categoria)
        deptos.append({"id": geo, "nombre": hechos.nombre[geo], "v": valor})
        if valor is not None:
            con_dato.append(valor)
    if not con_dato:
        return panel_vacio(spec["paneles"]["mapa"]["titulo"],
                           "No hay stock en el año elegido.")
    escala = pr.quintiles(con_dato)
    rampa = ctx.colores.rampa("cabezas")
    for fila in deptos:
        if fila["v"] is None:
            fila["color"] = ctx.colores.sin_dato
        else:
            fila["color"] = rampa[min(pr.clase_de(fila["v"], escala["cortes"]), len(rampa)) - 1]
        fila["t"] = ctx.texto(fila["v"]) if fila["v"] is not None else "S/D"
    total = hechos.total_anual(anio, categoria)
    declarado = spec["paneles"]["mapa"]
    selecciona = declarado.get("click_departamento") == EN_LA_MISMA_VISTA
    return {
        "titulo": spec["paneles"]["mapa"]["titulo"],
        "subtitulo": ctx.subtitulo_unidad("cabezas", categoria),
        "pie": pie,
        "geojson": GEOJSON,
        # El clic en un departamento cambia los datos de ESTA pagina (JC, "GanBov ST" E121:
        # "Seleccionando un departamento del mapa lleva a página de datos (como en agri)").
        "accion": declarado.get("rotulo_accion"),
        "accion_con_departamento": (declarado.get("seleccion_departamento") or {}).get(
            "rotulo_cambiar"),
        "selecciona": selecciona,
        "ficha": None,
        # Nombres de los departamentos sobre el mapa: lo decide el spec, como en agricultura
        # (desvio de la maqueta, backlog 110). Este constructor lo usan stocks, estratos,
        # vacunaciones, leche y regimenes de todas las especies.
        "rotulos": bool(declarado.get("rotulos_departamento")),
        "aspecto": aspecto_mapa(), "relacion": relacion_mapa(),
        "deptos": deptos,
        "unidad": "cabezas",
        "escala": escala_del_panel_mapa(ctx, deptos, escala, rampa, "cabezas"),
        "total": "Total provincial: %s cabezas" % ctx.texto(total),
    }


# ---------------------------------------------------------------------------
# Bovinos - Stocks (hoja "GanBov ST" de la maqueta de ganaderia, 9-oct-2026)
# ---------------------------------------------------------------------------
# La hoja se lee por los anclajes de sus imagenes y son TRES PARES: a la izquierda un
# grafico, a la derecha su tabla. Arriba de todo, el mapa a la izquierda y la tabla por
# departamento a la derecha. Las columnas de las tablas van en el orden de JC -Vacas,
# Vaquillonas, Novillos, Novillitos, Terneros, Terneras, Toros, Toritos, Bueyes- que NO es
# el alfabetico ni el del mart: es el orden en que se lee un rodeo, de la vaca al buey.

CATEGORIAS_BOVINAS_JC = ["Vacas", "Vaquillonas", "Novillos", "Novillitos", "Terneros",
                         "Terneras", "Toros", "Toritos", "Bueyes"]


def _cab(ctx, anio, categoria, medida="cabezas", geo=None):
    """El valor de la provincia (geo None) o de UN departamento: lo que cambia cuando se
    elige un departamento en el mapa (la capa departamental de los tableros de stock)."""
    if geo:
        return ctx.hechos.total_depto(anio, geo, categoria, medida)
    return ctx.hechos.total_anual(anio, categoria, medida)


def _con_departamento(ctx, titulo, geo):
    """El titulo de un cuadro recortado a un departamento: el de JC mas el departamento."""
    return "%s - Dto %s" % (titulo, ctx.hechos.nombre[geo]) if geo else titulo


def _cat_bovinas(ctx, cual="serie"):
    """Las categorias de JC que la base realmente trae, en SU orden.

    Bovinos usa el orden fijo de su hoja. Las otras especies lo declaran en su comunes
    (`categorias.orden`, y si el detalle por departamento o por estrato nombra distinto a las
    categorias -bubalinos, equinos- `orden_departamentos` / `orden_estratos`).
    """
    orden = getattr(ctx, "orden_tabla", {}).get(cual) or CATEGORIAS_BOVINAS_JC
    presentes = getattr(ctx, "categorias_de", {}).get(cual) or ctx.categorias
    return [c for c in orden if c in presentes]


def _cats_del_panel(ctx, declarado, cual):
    """Las categorias de una tabla: las que el spec nombre en el panel (`categorias`, con el
    orden de las columnas de JC en ESA tabla) o las de la especie."""
    if declarado.get("categorias"):
        presentes = set(getattr(ctx, "categorias_de", {}).get(cual) or ctx.categorias)
        return [c for c in declarado["categorias"] if c in presentes]
    return _cat_bovinas(ctx, cual)


def _rotulo_cat(declarado, categoria):
    """El encabezado de una columna de categoria: el de JC en esa tabla (`etiquetas`), que a
    veces va en singular ("Padrillo", "Cerda") aunque la fuente diga "Padrillos"."""
    return (declarado.get("etiquetas") or {}).get(categoria, categoria)


def _celda_cab(ctx, valor):
    """Una celda de cabezas. El guion es el de JC: en su tabla los ceros van como '-'."""
    if valor is None:
        return "S/D"
    if not valor:
        return "-"
    return ctx.texto(valor)


def _columnas_extra(declarado):
    """Las columnas de conteo que van despues del total (UP, establecimientos).

    Bovinos declara una sola, `encabezado_up`; las otras especies la lista `columnas_extra`,
    cada una con su medida y, si sale de la base por estrato y no de la principal,
    `origen: estrato` (porcinos y bubalinos cuentan sus UP por RENSPA ahi).
    """
    if "columnas_extra" in declarado:
        return declarado["columnas_extra"] or []
    if declarado.get("encabezado_up"):
        return [{"medida": "unidades_productivas", "encabezado": declarado["encabezado_up"]}]
    return []


def _conteo(ctx, anio, geo, extra):
    """Una medida de conteo de la provincia (geo None) o de un departamento."""
    if extra.get("origen") == "estrato":
        return (ctx.hechos.total_estratos_depto(anio, geo, extra["medida"]) if geo
                else ctx.hechos.total_estratos_provincia(anio, extra["medida"]))
    return (ctx.hechos.total_depto(anio, geo, ctx.agregado, extra["medida"]) if geo
            else ctx.hechos.total_anual(anio, ctx.agregado, extra["medida"]))


def panel_stock_tabla_departamentos(ctx, spec, anio, pie):
    """Cuadro 1: los 27 departamentos por categoria, con el total provincial arriba.

    Es la tabla que JC pega en la fila 16 de su hoja. La fila TOTAL PROV va PRIMERA y
    resaltada, como en su dibujo: la lectura arranca por el total y despues baja al detalle.
    """
    declarado = spec["paneles"]["tabla-departamentos"]
    cats = _cats_del_panel(ctx, declarado, "departamentos")
    extras = _columnas_extra(declarado)
    columnas = [{"etiqueta": declarado["encabezado_geo"], "num": False}]
    columnas += [{"etiqueta": _rotulo_cat(declarado, c), "num": True} for c in cats]
    columnas += [{"etiqueta": declarado["encabezado_total"], "num": True}]
    columnas += [{"etiqueta": e["encabezado"], "num": True} for e in extras]

    def fila(nombre, geo):
        celdas = [nombre]
        for c in cats:
            celdas.append(_celda_cab(ctx, ctx.hechos.total_depto(anio, geo, c) if geo
                                     else ctx.hechos.total_anual(anio, c)))
        celdas.append(_celda_cab(ctx, ctx.hechos.total_depto(anio, geo, ctx.agregado) if geo
                                 else ctx.hechos.total_anual(anio, ctx.agregado)))
        for extra in extras:
            celdas.append(_celda_cab(ctx, _conteo(ctx, anio, geo, extra)))
        return celdas

    deptos = ctx.hechos.deptos_con_stock(anio)
    if not deptos:
        return panel_vacio(titulo_literal(declarado["titulo"], anio=str(anio)),
                           "No hay datos por departamento para el año elegido.")
    filas = [{"celdas": fila(declarado["rotulo_total"], None), "actual": True}]
    for geo in sorted(deptos, key=lambda g: pr.clave_alfabetica(ctx.hechos.nombre[g])):
        filas.append({"geo": geo, "celdas": fila(ctx.hechos.nombre[geo], geo)})
    return {
        "titulo": titulo_literal(declarado["titulo"], anio=str(anio)),
        "subtitulo": ctx.subtitulo_unidad("cabezas"),
        "pie": pie,
        "nota": limpiar(declarado.get("nota") or ""),
        "columnas": columnas,
        "filas": filas,
    }


def panel_stock_tabla_departamento_estratos(ctx, spec, anio, pie):
    """El cuadro grande de las hojas de Estratos: cada departamento abierto por estrato.

    Es la tabla de JC "Stocks ovinos por categoría, estrato, cantidad de Establecimientos y UP
    por departamento": una fila por departamento y estrato con sus establecimientos, sus UP
    (RENSPA), el total de cabezas y las categorias, y debajo de cada departamento su fila
    "Total <departamento>" resaltada.

    Lo que cada hoja de JC dibuja distinto lo declara el spec del panel (13-oct-2026):
    - `total`: donde va la fila de la provincia: `arriba`, `abajo` o `no` (las copias de la
      tabla de ovinos no la tienen, y en caprinos la suma de esta base -500.953- no cierra
      con el stock de la pagina -484.091-, asi que mostrarla confunde).
    - `subtotal: varios`: la fila "Total X" solo cuando el departamento tiene MAS de un
      estrato (JC, "GanBuba ST" E115: "Se agrupan cuando un departamento tiene más de 1
      estrato"); `rotulo_subtotal` es su texto ("Tot {departamento}").
    - `columna_pct`: una ultima columna con el % del departamento en el total provincial,
      escrita en la fila que cierra cada departamento ("% Depart." de bubalinos).
    - `categorias`, `etiquetas` y `estrato_con_numero`: columnas y rotulos de JC.
    """
    declarado = spec["paneles"]["tabla-departamento-estratos"]
    titulo = titulo_literal(declarado["titulo"], anio=str(anio))
    hechos = ctx.hechos
    estratos = hechos.estratos(anio)
    if not estratos:
        return panel_vacio(titulo, "La base por estrato no trae el año elegido.")
    cats = _cats_del_panel(ctx, declarado, "estratos")
    extras = declarado.get("columnas_extra") or []
    pct_col = declarado.get("columna_pct")
    columnas = ([{"etiqueta": declarado["encabezado_geo"], "num": False}]
                + [{"etiqueta": e["encabezado"], "num": True} for e in extras]
                + [{"etiqueta": declarado.get("encabezado_estrato", "Estrato"), "num": False},
                   {"etiqueta": declarado["encabezado_total"], "num": True}]
                + [{"etiqueta": _rotulo_cat(declarado, c), "num": True} for c in cats]
                + ([{"etiqueta": pct_col, "num": True}] if pct_col else []))
    total_prov = hechos.total_estratos_provincia(anio, "cabezas")

    def pct(valor):
        if not pct_col:
            return []
        if valor is None:
            return [""]
        return [pr.fmt_pct(valor / total_prov * 100, 2) if total_prov else "S/D"]

    def celdas(rotulo, estrato_texto, conteos, cabezas, porcentaje=None):
        return ([rotulo] + [_celda_cab(ctx, v) for v in conteos] + [estrato_texto]
                + [_celda_cab(ctx, v) for v in cabezas] + pct(porcentaje))

    def suma(valores):
        reales = [v for v in valores if v is not None]
        return sum(reales) if reales else None

    def fila_provincia():
        return {"celdas": celdas(
            declarado["rotulo_total"], "",
            [hechos.total_estratos_provincia(anio, x["medida"]) for x in extras],
            [total_prov] + [suma(hechos.total_estrato(anio, e, c) for e in estratos)
                            for c in cats],
            total_prov), "actual": True}

    donde_total = declarado.get("total", "arriba")
    filas = [fila_provincia()] if donde_total == "arriba" else []
    solo_varios = declarado.get("subtotal") == "varios"
    plantilla_sub = declarado.get("rotulo_subtotal", "Total {departamento}")
    deptos = sorted({g for (a, g, e, c, m) in hechos.estrato if a == anio},
                    key=lambda g: pr.clave_alfabetica(hechos.nombre[g]))
    for geo in deptos:
        nombre = hechos.nombre[geo]
        propios = [e for e in estratos
                   if hechos.total_estrato(anio, e, ctx.agregado, "cabezas", geo) is not None]
        total_dto = hechos.total_estratos_depto(anio, geo, "cabezas")
        con_subtotal = not solo_varios or len(propios) > 1
        for i, estrato in enumerate(propios):
            fila = {"geo": geo, "celdas": celdas(
                nombre,
                _rotulo_estrato(estrato, declarado.get("estrato_con_numero")),
                [hechos.total_estrato(anio, estrato, ctx.agregado, x["medida"], geo)
                 for x in extras],
                [hechos.total_estrato(anio, estrato, ctx.agregado, "cabezas", geo)]
                + [hechos.total_estrato(anio, estrato, c, "cabezas", geo) for c in cats],
                None if con_subtotal else total_dto)}
            if i == 0:
                fila["inicia_grupo"] = True
            filas.append(fila)
        if not con_subtotal:
            continue
        filas.append({"geo": geo, "celdas": celdas(
            plantilla_sub.replace("{departamento}", nombre), "",
            [hechos.total_estratos_depto(anio, geo, x["medida"]) for x in extras],
            [total_dto]
            + [suma(hechos.total_estrato(anio, e, c, "cabezas", geo) for e in propios)
               for c in cats],
            total_dto),
            "actual": True})
    if donde_total == "abajo":
        filas.append(fila_provincia())
    return {
        "titulo": titulo,
        "subtitulo": ctx.subtitulo_unidad("cabezas"),
        "pie": pie,
        "nota": limpiar(declarado.get("nota") or ""),
        "columnas": columnas,
        "filas": filas,
    }


def panel_stock_tabla_estratos(ctx, spec, anio, pie, geo=None):
    """Los tramos de tamanio del establecimiento: uno por fila, en el orden de la fuente.

    Columnas: las categorias, el total de cabezas y los conteos (establecimientos, UP), que
    es como JC titula el cuadro ("Estratos del stock equino, totales, Establecimientos y UP").
    La fila TOTAL PROV va primera y resaltada, igual que en la tabla por departamento.
    El anio es el de la base por estrato: si el elegido no lo tiene, el cuadro lo dice.

    Con `geo`, los tramos de UN departamento (el clic del mapa de equinos: JC, "GanEqui"
    E184, "Datos de stocks y UP por categorías" del departamento).
    `conteos_primero: true` pone Establec. y UP antes del total, como en la tabla de
    equinos de JC; `sin_total: true` saca la fila de la provincia (caprinos, cuyo total de
    esta base no cierra con el de la pagina).
    """
    declarado = spec["paneles"]["tabla-estratos"]
    titulo = _con_departamento(ctx, titulo_literal(declarado["titulo"], anio=str(anio)), geo)
    estratos = ctx.hechos.estratos(anio)
    if geo:
        estratos = [e for e in estratos
                    if ctx.hechos.total_estrato(anio, e, ctx.agregado, "cabezas", geo)
                    is not None]
    if not estratos:
        return panel_vacio(titulo, "La base por estrato no trae el año elegido."
                           if not geo else "El departamento no tiene datos por estrato.")
    # `con_categorias: false` es la version RESUMIDA de caprinos ("Participación del stock
    # caprino y cantidad de UP por estrato": Estrato | UP | Cabezas): sin categorias y con
    # los conteos ANTES del total, que es el orden de sus columnas.
    con_categorias = declarado.get("con_categorias", True)
    conteos_primero = declarado.get("conteos_primero", not con_categorias)
    cats = _cats_del_panel(ctx, declarado, "estratos") if con_categorias else []
    extras = declarado.get("columnas_extra") or []
    columnas = [{"etiqueta": declarado.get("encabezado_estrato", "Estrato"), "num": False}]
    cats_col = [{"etiqueta": _rotulo_cat(declarado, c), "num": True} for c in cats]
    total_col = [{"etiqueta": declarado["encabezado_total"], "num": True}]
    extras_col = [{"etiqueta": e["encabezado"], "num": True} for e in extras]
    columnas += ((extras_col + total_col + cats_col) if conteos_primero
                 else (cats_col + total_col + extras_col))

    def fila(rotulo, estrato):
        if estrato is None and geo:
            total = ctx.hechos.total_estratos_depto(anio, geo, "cabezas")
            por_cat = [sum(ctx.hechos.total_estrato(anio, e, c, "cabezas", geo) or 0.0
                           for e in estratos) for c in cats]
            conteos = [ctx.hechos.total_estratos_depto(anio, geo, x["medida"]) for x in extras]
        elif estrato is None:
            total = ctx.hechos.total_estratos_provincia(anio, "cabezas")
            por_cat = [sum(ctx.hechos.total_estrato(anio, e, c) or 0.0 for e in estratos)
                       for c in cats]
            conteos = [ctx.hechos.total_estratos_provincia(anio, x["medida"]) for x in extras]
        else:
            total = ctx.hechos.total_estrato(anio, estrato, ctx.agregado, "cabezas", geo)
            por_cat = [ctx.hechos.total_estrato(anio, estrato, c, "cabezas", geo) for c in cats]
            conteos = [ctx.hechos.total_estrato(anio, estrato, ctx.agregado, x["medida"], geo)
                       for x in extras]
        valores = ((conteos + [total] + por_cat) if conteos_primero
                   else (por_cat + [total] + conteos))
        return [rotulo] + [_celda_cab(ctx, v) for v in valores]

    filas = [] if declarado.get("sin_total") else [
        {"celdas": fila(declarado["rotulo_total"] if not geo
                        else "Total %s" % ctx.hechos.nombre[geo], None), "actual": True}]
    filas += [{"celdas": fila(_rotulo_estrato(e), e)} for e in estratos]
    return {
        "titulo": titulo,
        "subtitulo": ctx.subtitulo_unidad("cabezas"),
        "pie": pie,
        "nota": limpiar(declarado.get("nota") or ""),
        "columnas": columnas,
        "filas": filas,
    }


def panel_stock_tabla_evolucion(ctx, spec, anio, pie, geo=None):
    """Cuadro 2: un anio por fila y una categoria por columna, toda la serie.

    El anio elegido en la barra queda marcado: el dato de la pantalla es ese.
    """
    declarado = spec["paneles"]["tabla-evolucion"]
    cats = _cats_del_panel(ctx, declarado, "serie")
    columnas = [{"etiqueta": declarado["encabezado_anio"], "num": False}]
    columnas += [{"etiqueta": _rotulo_cat(declarado, c), "num": True} for c in cats]
    columnas += [{"etiqueta": declarado["encabezado_total"], "num": True}]
    filas = []
    for a in ctx.anios:
        celdas = [str(a)] + [_celda_cab(ctx, _cab(ctx, a, c, geo=geo)) for c in cats]
        celdas.append(_celda_cab(ctx, _cab(ctx, a, ctx.agregado, geo=geo)))
        filas.append({"celdas": celdas, "actual": a == anio})
    return {
        "titulo": _con_departamento(ctx, titulo_literal(
            declarado["titulo"], desde=str(ctx.anios[0]), hasta=str(ctx.anios[-1])), geo),
        "subtitulo": ctx.subtitulo_unidad("cabezas"),
        "pie": pie,
        "nota": limpiar(declarado.get("nota") or ""),
        "columnas": columnas,
        "filas": filas,
    }


def _titulo_departamento_anios(ctx, titulo, geo):
    """ "... stock bovino total por departamento - ..." -> "... stock bovino total Dto AGUIRRE
    - ..." (JC, "SID Muestra Dto-xGanad" G87-G88). Si el titulo no dice "por departamento", el
    departamento va al final, como en los otros cuadros recortados."""
    if not geo:
        return titulo
    if "por departamento" in titulo:
        return titulo.replace("por departamento", "Dto %s" % ctx.hechos.nombre[geo], 1)
    return _con_departamento(ctx, titulo, geo)


def panel_stock_tabla_departamento_anios(ctx, spec, anio, pie, geo=None):
    """Cuadro 3: la matriz departamento x anio del total de cabezas.

    Con un departamento elegido (`geo`) es SOLO su fila, y el titulo nombra al departamento en
    vez de decir "por departamento" (JC, hoja "SID Muestra Dto-xGanad", G86-G88: "De la tabla
    original, SOLO PONER LOS DATOS DEL DEPARTAMENTO Y NO DE TODA LA PROVINCIA / PONER EL NOMBRE
    DEL DEPARTAMENTO EN VEZ DE 'POR DEPARTAMENTO'"). Vale en Ganaderia y en el SID."""
    declarado = spec["paneles"]["tabla-departamento-anios"]
    # Los anios del DETALLE departamental, que en ovinos y caprinos no son los de la serie
    # provincial (la serie arranca en 2008 y los departamentos son la foto de 2025).
    anios_depto = getattr(ctx, "anios_filtro", ctx.anios)
    desde = int(declarado.get("desde") or anios_depto[0])
    anios = [a for a in anios_depto if a >= desde]
    columnas = [{"etiqueta": declarado["encabezado_geo"], "num": False}]
    columnas += [{"etiqueta": str(a), "num": True} for a in anios]
    # `sin_total`: JC no pone la fila TOTAL PROV en esta matriz ("GanBov ST", "GanEqui"): el
    # total por anio ya esta en la tabla de evolucion de al lado.
    if geo:
        filas = [{"geo": geo, "actual": True,
                  "celdas": [ctx.hechos.nombre[geo]]
                            + [_celda_cab(ctx, ctx.hechos.total_depto(a, geo, ctx.agregado))
                               for a in anios]}]
    else:
        filas = [] if declarado.get("sin_total") else [
            {"celdas": [declarado["rotulo_total"]]
                       + [_celda_cab(ctx, ctx.hechos.total_anual(a, ctx.agregado))
                          for a in anios],
             "actual": True}]
        for otro in sorted(ctx.hechos.deptos_con_stock(),
                           key=lambda g: pr.clave_alfabetica(ctx.hechos.nombre[g])):
            filas.append({"geo": otro,
                          "celdas": [ctx.hechos.nombre[otro]]
                                    + [_celda_cab(ctx, ctx.hechos.total_depto(a, otro,
                                                                              ctx.agregado))
                                       for a in anios]})
    return {
        "titulo": _titulo_departamento_anios(ctx, titulo_literal(
            declarado["titulo"], desde=str(anios[0]), hasta=str(anios[-1])), geo),
        "subtitulo": ctx.subtitulo_unidad("cabezas"),
        "pie": pie,
        "nota": limpiar(declarado.get("nota") or ""),
        "columnas": columnas,
        "filas": filas,
    }


def panel_stock_barras_total(ctx, spec, anio, pie, geo=None):
    """El grafico de la izquierda del primer par: el stock total, un barra por anio.

    Se emite con el contrato de `apiladas` y UNA sola serie, que es como el sitio dibuja
    barras: la forma `tendencia` dibuja una linea y JC lo pinta en barras.
    """
    declarado = spec["paneles"]["evolucion-total"]
    puntos = [_cab(ctx, a, ctx.agregado, geo=geo) for a in ctx.anios]
    return {
        "titulo": _con_departamento(ctx, titulo_literal(
            declarado["titulo"], desde=str(ctx.anios[0]), hasta=str(ctx.anios[-1])), geo),
        "subtitulo": ctx.subtitulo_unidad("cabezas"),
        "pie": pie,
        "nota": limpiar(declarado.get("nota") or ""),
        # El eje va con DOS DIGITOS y el tooltip con el anio entero, que es lo que ya hacia
        # `panel_tendencia_stock`. Con catorce anios en un cuadro de 423 px los "2012" se
        # pegan unos con otros y el eje se lee como una tira de numeros sin separacion.
        "x": [str(a)[2:] for a in ctx.anios],
        "etiquetas": [str(a) for a in ctx.anios],
        "series": [{
            "nombre": declarado["medida_nombre"],
            # El MISMO color que el mapa de al lado. Es la regla que fijo Francisco el
            # 2-oct-2026 en agricultura ("el color del mapa de produccion y la linea del
            # grafico de produccion debe ser del mismo color"): el color es lo que dice de
            # que variable se esta hablando, y tener la misma en marron en el mapa y en
            # verde en el grafico de al lado no se sostiene. `solido` lo resuelve por TIPO
            # de variable, asi que no se elige a mano: cabezas es la rampa marron de
            # ganaderia.
            "color": ctx.colores.solido("cabezas"),
            "puntos": puntos,
            "textos": [(ctx.texto(p) + " cabezas") if p is not None else "S/D"
                       for p in puntos],
        }],
        "totales": [(ctx.texto(p) + " cabezas") if p is not None else "S/D" for p in puntos],
        "eje": ctx.eje([p for p in puntos if p is not None], "cabezas"),
    }


def panel_stock_barras_categorias(ctx, spec, anio, pie, geo=None):
    """El grafico del segundo par: las nueve categorias apiladas, un anio por barra."""
    declarado = spec["paneles"]["evolucion-categorias"]
    cats = _cat_bovinas(ctx)
    # JC arranca este grafico en 2012 aunque la serie total venga desde antes (ovinos,
    # caprinos y equinos): con quince barras apiladas mas ya no se leen las categorias.
    anios = [a for a in ctx.anios if a >= int(declarado.get("desde") or ctx.anios[0])]
    series, totales = [], []
    for c in cats:
        puntos = [_cab(ctx, a, c, geo=geo) for a in anios]
        series.append({"nombre": c, "color": ctx.color_categoria[c],
                       "puntos": puntos, "textos": []})
    for i, a in enumerate(anios):
        suma = sum(s["puntos"][i] or 0.0 for s in series)
        totales.append(ctx.texto(suma) + " cabezas")
        for s in series:
            v = s["puntos"][i]
            s["textos"].append("S/D" if v is None else "%s · %s cabezas" % (
                pr.fmt_numero(v / suma * 100.0, 1) + "%" if suma else "S/D",
                pr.fmt_numero(v, 0)))
    return {
        "titulo": _con_departamento(ctx, titulo_literal(
            declarado["titulo"], desde=str(anios[0]), hasta=str(anios[-1])), geo),
        "subtitulo": ctx.subtitulo_unidad("cabezas"),
        "pie": pie,
        # El eje va con DOS DIGITOS y el tooltip con el anio entero, que es lo que ya hacia
        # `panel_tendencia_stock`. Con catorce anios en un cuadro de 423 px los "2012" se
        # pegan unos con otros y el eje se lee como una tira de numeros sin separacion.
        "x": [str(a)[2:] for a in anios],
        "etiquetas": [str(a) for a in anios],
        "series": series,
        "totales": totales,
        # Las barras van APILADAS: el eje tiene que llegar a la suma de cada anio, no al
        # maximo de una categoria suelta. Con el maximo suelto el apilado se cortaba en el
        # tope del eje (porcinos: eje hasta 60.000 con barras de 135.000).
        "eje": ctx.eje([sum(s["puntos"][i] or 0.0 for s in series)
                        for i in range(len(anios))], "cabezas"),
    }


def _porcion(ctx, nombre, valor, total, color, unidad):
    return {"n": nombre, "v": valor, "t": "%s %s" % (ctx.texto(valor), unidad),
            "pct": pr.fmt_pct(valor / total * 100, 1) if total else "S/D", "color": color}


def panel_stock_anillo_departamentos(ctx, spec, anio, pie, geo=None):
    """Participacion por departamento en el stock: los N primeros y el "Resto".

    Es el anillo que JC pega al pie de la columna izquierda en las hojas de stock de cada
    especie ("Participación por departamento en el stock total año 2025"). Los N primeros
    los decide el dato del anio elegido (siempre el TOTAL), de mayor a menor; cuantos son lo dice
    el spec (`cuantos`), porque JC no muestra la misma cantidad en todas las especies.
    """
    declarado = spec["paneles"]["anillo-departamentos"]
    titulo = titulo_literal(declarado["titulo"], anio=str(anio))
    hechos = ctx.hechos
    categoria = ctx.agregado
    valores = [(hechos.total_depto(anio, g, categoria), hechos.nombre[g]) for g in hechos.deptos]
    valores = sorted([(v, n) for v, n in valores if v],
                     key=lambda t: (-t[0], pr.clave_alfabetica(t[1])))
    if not valores:
        return panel_vacio(titulo, "No hay stock por departamento para la selección.")
    total = sum(v for v, _ in valores)
    # Cinco y "Resto" por defecto: regla de JC del 25-oct-2026 mirando el anillo de
    # departamentos ("NORMALMENTE NO CONVIENE PONER MAS DE 5 ANTES DE 'RESTO'").
    cuantos = int(declarado.get("cuantos", 5))
    primeros = valores[:cuantos]
    # Con un departamento elegido, ese departamento FIGURA siempre aunque no este entre los
    # primeros (JC, "SID Muestra Dto-xGanad" G95: "SEA CUAL FUERE LA PARTICIPACION DEL
    # DEPARTAMENTO, SIEMPRE DEBERA FIGURAR EL QUE SE ESTA ANALIZANDO, AUNQUE SEA EN % MUY BAJOS").
    elegido = ctx.hechos.nombre.get(geo) if geo else None
    if elegido and all(n != elegido for _, n in primeros):
        primeros = primeros + [(v, n) for v, n in valores if n == elegido]
    partes = [(n, v) for v, n in primeros]
    resto = total - sum(v for v, _ in primeros)
    if resto:
        partes.append((declarado.get("rotulo_resto", "Resto"), resto))
    colores = ctx.colores.por_categoria([n for n, _ in partes], respetar_orden=True)
    centro, prefijo = pr.fmt_compacto(total)
    return {
        "titulo": titulo,
        "subtitulo": ctx.subtitulo_unidad("cabezas", categoria),
        "pie": pie,
        "centro": centro,
        "centro_unidad": (prefijo + " cabezas").strip(),
        "centro_nota": "total provincial",
        "porciones": [_porcion(ctx, n, v, total, colores[n], "cabezas") for n, v in partes],
    }


def _rotulo_estrato(texto, con_numero=False):
    """'2. Entre 6 y 15 equidos.' -> 'Entre 6 y 15', como los escribe JC en sus tablas y
    anillos (13-oct-2026): sin el numero de orden (el orden ya lo da la fila), sin el nombre
    de la especie al final y sin el punto. `con_numero` lo deja ("3. Entre 101 y 250"), que
    es como JC los escribe en la tabla de bubalinos."""
    numero = ""
    cuerpo = texto
    if texto[:1].isdigit() and "." in texto:
        numero, cuerpo = texto.split(".", 1)
    palabras = cuerpo.split()
    while palabras and palabras[-1].strip(".").isalpha() and len(palabras) > 2:
        palabras.pop()
    limpio = " ".join(palabras).rstrip(".").strip()
    return ("%s. %s" % (numero.strip(), limpio)) if con_numero and numero else limpio


def panel_stock_anillo_estratos(ctx, spec, anio, id_panel, medida, unidad, pie):
    """Participacion de cada tramo de tamanio en el stock (cabezas) o en las UP (RENSPA)."""
    declarado = spec["paneles"][id_panel]
    titulo = titulo_literal(declarado["titulo"], anio=str(anio))
    estratos = ctx.hechos.estratos(anio)
    partes = [(e, ctx.hechos.total_estrato(anio, e, ctx.agregado, medida)) for e in estratos]
    partes = [(e, v) for e, v in partes if v]
    if not partes:
        return panel_vacio(titulo, "La base por estrato no trae el año elegido.")
    total = sum(v for _, v in partes)
    rotulos = [_rotulo_estrato(e) for e, _ in partes]
    colores = ctx.colores.por_categoria(rotulos, respetar_orden=True)
    centro, prefijo = pr.fmt_compacto(total)
    return {
        "titulo": titulo,
        "subtitulo": ctx.subtitulo_unidad("cabezas") if medida == "cabezas"
                     else declarado["subtitulo"],
        "pie": pie,
        "centro": centro,
        "centro_unidad": (prefijo + " " + unidad).strip(),
        "centro_nota": "total provincial",
        "porciones": [_porcion(ctx, r, v, total, colores[r], unidad)
                      for r, (_, v) in zip(rotulos, partes)],
    }


def _sin_prefijo(categoria, prefijo):
    return categoria[len(prefijo):].strip() if prefijo and categoria.startswith(prefijo) \
        else categoria


def panel_stock_tabla_faena(ctx, spec, anio, pie):
    """Lo vendido para faena en el anio, por categoria: tn, precio promedio y VBP.

    Hoja "GanBuba ST" de JC ("Evolución de las categorías vendidas para faena - Tns, precio
    promedio y VBP (*)"). El precio es el PROMEDIO SIMPLE de las lineas de venta, que es la
    cuenta de JC (decision del 13-oct-2026, backlog 85), y el VBP de cada categoria es sus tn
    x 1.000 x ese precio (ver pipeline/comercializacion.py). Contra su maqueta da exacto:
    novillito 2.518 $/kg y VBP total $ 3.581,2 millones.
    """
    declarado = spec["paneles"]["tabla-faena"]
    titulo = titulo_literal(declarado["titulo"], anio=str(anio))
    faena = ctx.faena
    prefijo = ctx.comunes["faena"].get("prefijo") or ""
    cats = [c for c in faena.categorias if faena.tn(anio, c)]
    if not cats:
        return panel_vacio(titulo, "No hay ventas para faena en el año elegido.")
    tn_total = sum(faena.tn(anio, c) for c in cats)
    vbp_total = sum(faena.vbp(anio, c) or 0.0 for c in cats)

    def fila(rotulo, tn, precio, vbp):
        return [rotulo, pr.fmt_numero(tn, 0),
                pr.fmt_pct(tn / tn_total * 100, 2) if tn_total else "S/D",
                ("$ " + pr.fmt_numero(precio, 0)) if precio is not None else "S/D",
                ("$ " + pr.fmt_numero(vbp / 1e6, 1)) if vbp is not None else "S/D",
                pr.fmt_pct(vbp / vbp_total * 100, 2) if vbp is not None and vbp_total else "S/D"]

    # Como lo dibuja JC ("GanBuba ST", tabla de faena): arriba "Bubalinos TOTAL" con las
    # toneladas solas, y el VBP total en un renglon propio al pie, debajo de su columna, con
    # el 100%. El total no lleva precio: un promedio de promedios no es un precio.
    filas = [{"celdas": [declarado["rotulo_total"], pr.fmt_numero(tn_total, 0), "", "", "", ""],
              "actual": True}]
    for c in cats:
        filas.append({"celdas": fila(declarado.get("prefijo_fila", "") + _sin_prefijo(c, prefijo),
                                     faena.tn(anio, c), faena.precio_promedio(anio, c),
                                     faena.vbp(anio, c))})
    filas.append({"celdas": ["", "", "", "", "$ " + pr.fmt_numero(vbp_total / 1e6, 1),
                             "100%"], "actual": True, "inicia_grupo": True})
    return {
        "titulo": titulo,
        "subtitulo": "En toneladas, pesos por kilo y millones de pesos corrientes",
        "pie": pr.pie_de_fuente(ctx.protocolo, faena.fuentes),
        "nota": limpiar(declarado.get("nota") or ""),
        "columnas": [{"etiqueta": e, "num": i > 0}
                     for i, e in enumerate(declarado["encabezados"])],
        "filas": filas,
    }


MESES_CORTOS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct",
                "nov", "dic"]


def panel_stock_precios_faena(ctx, spec, id_panel, pie):
    """El precio mensual declarado en la venta a faena, una linea por categoria.

    Son los dos graficos de lineas al pie de la hoja de bubalinos ("Precio declarado venta a
    faena - Novillo y Novillito - $/Kg en pie"). El precio de cada mes es el promedio simple
    de las lineas de ese mes; un mes sin ventas de esa categoria queda como hueco.
    """
    declarado = spec["paneles"][id_panel]
    faena = ctx.faena
    prefijo = ctx.comunes["faena"].get("prefijo") or ""
    desde = int(declarado["desde"])
    meses = [(a, m) for a, m in faena.meses if a >= desde]
    series, todos = [], []
    colores = ctx.colores.por_categoria(declarado["categorias"], respetar_orden=True)
    for categoria in declarado["categorias"]:
        puntos = [faena.precio_promedio(a, categoria, m) for a, m in meses]
        todos.extend(v for v in puntos if v is not None)
        series.append({"nombre": _sin_prefijo(categoria, prefijo),
                       "color": colores[categoria], "apilado": False,
                       "puntos": puntos,
                       "textos": [("$ %s por kilo" % pr.fmt_numero(v, 0)) if v is not None
                                  else "S/D" for v in puntos]})
    titulo = declarado["titulo"]
    if not todos:
        return panel_vacio(titulo, "No hay precios declarados para estas categorías.")
    marcas = pr.marcas_eje(0.0, max(todos))
    return {
        "titulo": titulo,
        "subtitulo": pr.subtitulo_por_unidad(ctx.protocolo, "$/kg"),
        "pie": pr.pie_de_fuente(ctx.protocolo, faena.fuentes),
        "x": ["%s-%s" % (MESES_CORTOS[m - 1], str(a)[2:]) for a, m in meses],
        "etiquetas": ["%s %d" % (MESES_CORTOS[m - 1], a) for a, m in meses],
        "series": series,
        "eje": {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
                "etiquetas": {clave_js(x): pr.fmt_numero(x, 0) for x in marcas["marcas"]},
                "nombre": "$/kg"},
    }


def panel_stock_contra_otra_base(ctx, spec, anio, pie, geo=None):
    """Dos series lado a lado por anio: la de esta base y la de OTRA base de stock.

    Es "Evolución de la cantidad de bovinos 1ra vacunación comparado a stocks" de la hoja
    "GanBov VAC": la vacunacion (base 228) contra el stock (base 48). Son dos magnitudes que se
    comparan, no partes de un total: van AGRUPADAS y no apiladas. Cada una sale de su propia
    base y no se mezclan en ningun numero. La otra base la declara el comunes
    (`comparar_con`); el nombre de cada serie, el spec.
    """
    declarado = spec["paneles"]["evolucion-vs-otra"]
    otra = ctx.comparado
    anios = [a for a in ctx.anios if a >= int(declarado.get("desde") or ctx.anios[0])]

    def serie(hechos, nombre, color):
        puntos = [(hechos.total_depto(a, geo, ctx.agregado) if geo
                   else hechos.total_anual(a, ctx.agregado)) for a in anios]
        return {"nombre": nombre, "color": color, "puntos": puntos,
                "textos": [(ctx.texto(p) + " cabezas") if p is not None else "S/D"
                           for p in puntos]}

    series = [serie(ctx.hechos, declarado["nombre_propia"], ctx.colores.solido("cabezas")),
              serie(otra, declarado["nombre_otra"], ctx.colores.comparacion("cabezas"))]
    todos = [p for s_ in series for p in s_["puntos"] if p is not None]
    return {
        "titulo": _con_departamento(ctx, titulo_literal(
            declarado["titulo"], desde=str(anios[0]), hasta=str(anios[-1])), geo),
        "subtitulo": ctx.subtitulo_unidad("cabezas"),
        "pie": pr.pie_de_fuente(ctx.protocolo, sorted(ctx.hechos.fuentes | otra.fuentes)),
        "nota": limpiar(declarado.get("nota") or ""),
        "x": [str(a)[2:] for a in anios],
        "etiquetas": [str(a) for a in anios],
        "series": series,
        "agrupadas": True,
        "totales": ["" for _ in anios],
        "eje": ctx.eje(todos, "cabezas"),
    }


# Los cuadros de stock que CAMBIAN al elegir un departamento en el mapa. El resto (el mapa,
# que es el selector; los anillos y las tablas por departamento, que son provinciales y solo
# remarcan su fila) quedan como estan.
PANELES_DEPARTAMENTALES = {
    "evolucion-total": panel_stock_barras_total,
    "evolucion-categorias": panel_stock_barras_categorias,
    "tabla-evolucion": panel_stock_tabla_evolucion,
    "evolucion-vs-otra": panel_stock_contra_otra_base,
    # La matriz departamento x anio queda en la fila del departamento (JC, SID G86-G88).
    "tabla-departamento-anios": panel_stock_tabla_departamento_anios,
}


# Los que cambian con el departamento Y dependen del anio elegido: van en cada combinacion de
# la capa, no en `comunes`. Hoy la tabla de estratos de equinos (JC, "GanEqui" E184: "Datos de
# stocks y UP por categorías" del departamento: sus UP solo estan en la base por estrato).
PANELES_DEPARTAMENTALES_POR_ANIO = {
    "tabla-estratos": panel_stock_tabla_estratos,
    # El anillo por departamento con el elegido siempre adentro (JC, SID G95).
    "anillo-departamentos": panel_stock_anillo_departamentos,
}

# Los que cambian con el departamento SIEMPRE, sin que el spec lo declare: son reglas de JC
# para toda la informacion departamental de stock.
SIEMPRE_CON_DEPARTAMENTO = ("anillo-departamentos",)


def capa_departamental_stock(ctx, spec, anios, pie):
    """Los mismos cuadros con los datos de UN departamento, un archivo por departamento.

    Mismo mecanismo que agricultura (`capa_departamental_cultivos`): el navegador baja el
    departamento que se clickeo y lo superpone sobre el combo provincial. Solo viaja lo que
    cambia: la banda de KPIs y los cuadros de `PANELES_DEPARTAMENTALES` que el spec use. La
    clave del combo es solo el anio, igual que en la capa provincial.
    """
    ids = [p["id"] for p in spec["paneles"]["orden"] if p["id"] in PANELES_DEPARTAMENTALES]
    por_anio = [p["id"] for p in spec["paneles"]["orden"]
                if p["id"] in PANELES_DEPARTAMENTALES_POR_ANIO
                and (p["id"] in SIEMPRE_CON_DEPARTAMENTO
                     or (spec["paneles"].get(p["id"]) or {}).get("cambia_con_departamento"))]
    capa = {}
    for geo in ctx.hechos.deptos_con_stock():
        combos, claves = {}, []
        for anio in anios:
            clave = str(anio)
            combos[clave] = {"kpis": indicadores_stock(ctx, spec, anio, geo),
                             "paneles": {i: PANELES_DEPARTAMENTALES_POR_ANIO[i](
                                 ctx, spec, anio, pie, geo) for i in por_anio}}
            if ctx.hechos.total_depto(anio, geo, ctx.agregado):
                claves.append(clave)
        # Los cuadros de evolucion son la serie ENTERA del departamento: no dependen del anio
        # elegido, asi que van una sola vez (`comunes`) y no repetidos en cada combinacion
        # (con el viejo filtro de categoria eran 140 en bovinos y 1,3 MB por departamento).
        # Por eso la tabla de evolucion departamental no marca el anio elegido.
        comunes = {i: PANELES_DEPARTAMENTALES[i](ctx, spec, None, pie, geo) for i in ids}
        capa[geo] = {"nombre": ctx.hechos.nombre[geo], "combos": combos, "comunes": comunes,
                     "claves": sorted(claves)}
    return capa


def panel_imagen(spec, id_panel):
    """Un cuadro que es una IMAGEN publicada por otro organismo, no un dato nuestro.

    Es el caso de las caravanas bovinas de la hoja "GanBov ST": JC pega la captura del tablero
    de control de SENASA, igual que con la faena ("Se baja directo el JPG de SENASA"), y no hay
    planilla con esos numeros (backlog 84). La imagen vive en site/assets/ (como los mapas
    forrajeros: se publica tal cual, el pipeline no la lee) y el spec declara su titulo, su
    fuente y su fecha. NO se actualiza con los Excels: hay que reemplazar el archivo.
    """
    declarado = spec["paneles"][id_panel]
    return {
        "titulo": declarado["titulo"],
        "subtitulo": declarado.get("subtitulo", ""),
        "pie": declarado["fuente"],
        "nota": limpiar(declarado.get("nota") or ""),
        "imagen": "%s/%s" % (PREFIJO, declarado["imagen"]),
        "alt": declarado["alt"],
    }


def panel_cifras(ctx, spec, id_panel):
    """Un cuadro de CIFRAS ESCRITAS EN EL SPEC: unas tarjetas y una serie mensual.

    Es el de caravanas bovinas de la hoja "GanBov ST" (Francisco, 12-oct-2026: "hardcodealo y
    no lo pongas como imagen"). No hay base de caravanas (backlog 84): los numeros se
    transcribieron del tablero de control de SENASA que JC pega en su maqueta y viven en el
    spec, que es configuracion y no codigo. No se actualizan con los Excels: el dia que llegue
    la base, este cuadro pasa a leerla y las cifras salen del spec.

    La faena equina de "GanEqui" (la usuaria, 13-oct-2026: "no quiero que sean imagenes,
    hardcodealos") usa las dos mitades por separado: un cuadro con tarjetas y sin serie, y otro
    con la serie y sin tarjetas. La serie puede ser UNA (`serie`) o VARIAS (`series`, una linea
    por frigorifico). Un punto que SENASA dibuja sin numero se lee del grafico y se declara en
    `aproximados` (indices): su texto sale con "≈" y la nota del cuadro lo explica.
    """
    declarado = spec["paneles"][id_panel]
    cifras = [{"etiqueta": c["etiqueta"],
               "valor": (pr.fmt_numero(c["valor"], c.get("decimales", 0))
                         + c.get("sufijo", ""))}
              for c in declarado.get("cifras") or []]
    salida = {
        "titulo": declarado["titulo"],
        "subtitulo": declarado.get("subtitulo", ""),
        "pie": declarado["fuente"],
        "nota": limpiar(declarado.get("nota") or ""),
        "cifras": cifras,
    }
    series_decl = declarado.get("series") or ([declarado["serie"]] if declarado.get("serie")
                                              else [])
    if not series_decl:
        return salida
    comun = series_decl[0]
    if len(series_decl) == 1:
        colores = {comun["nombre"]: ctx.colores.solido(comun.get("medida", "cabezas"))}
    else:
        colores = ctx.colores.por_categoria([s["nombre"] for s in series_decl],
                                            respetar_orden=True)
    series = []
    for s in series_decl:
        puntos = [float(v) if v is not None else None for v in s["valores"]]
        aproximados = set(s.get("aproximados") or [])
        unidad = s.get("unidad", comun.get("unidad", ""))
        textos = []
        for i, v in enumerate(puntos):
            if v is None:
                textos.append("S/D")
                continue
            texto_v = ("%s %s" % (pr.fmt_numero(v, 0), unidad)).strip()
            textos.append(("≈ " + texto_v + " (leído del gráfico)") if i in aproximados
                          else texto_v)
        series.append({"nombre": s["nombre"], "color": colores[s["nombre"]], "apilado": False,
                       "puntos": puntos, "textos": textos})
    maximo = max(v for s in series for v in s["puntos"] if v is not None)
    marcas = pr.marcas_eje(0.0, maximo)
    salida.update({
        "subtitulo_serie": declarado.get("titulo_serie", comun.get("titulo", "")),
        "x": comun["rotulos"],
        "etiquetas": comun.get("etiquetas") or comun["rotulos"],
        "series": series,
        "eje": {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
                "etiquetas": {clave_js(x): pr.fmt_numero(x, 0) for x in marcas["marcas"]},
                "nombre": comun.get("eje", "")},
    })
    return salida


def panel_anillo_fijo(ctx, spec, id_panel):
    """Un ANILLO escrito en el spec (`anillo-fijo-*`): porciones que no salen de ninguna base.

    Es la torta de categorias de la faena equina que JC pega de SENASA en "GanEqui" (la
    usuaria, 13-oct-2026: "no quiero que sean imagenes"). SENASA la publica SIN numeros, solo
    con los nombres: las proporciones se midieron sobre el dibujo (el angulo de cada porcion,
    con el borde en el medio del separador blanco) y van marcadas como aproximadas
    (`aproximado: true`), con el "≈" en cada porcentaje y la nota del cuadro. El dia que haya
    una base de faena equina, este cuadro pasa a leerla."""
    declarado = spec["paneles"][id_panel]
    partes = [(p["nombre"], float(p["valor"])) for p in declarado["porciones"]]
    total = sum(v for _, v in partes)
    aproximado = bool(declarado.get("aproximado"))
    colores = ctx.colores.por_categoria([n for n, _ in partes], respetar_orden=True)
    porciones = []
    for nombre, valor in partes:
        pct = pr.fmt_pct(valor / total * 100, 1)
        porciones.append({"n": nombre, "v": valor,
                          "t": ("≈ %s (proporción leída del gráfico)" % pct) if aproximado
                          else pct,
                          "pct": ("≈ " + pct) if aproximado else pct,
                          "color": colores[nombre]})
    return {"titulo": declarado["titulo"], "subtitulo": declarado.get("subtitulo", ""),
            "pie": declarado["fuente"], "nota": limpiar(declarado.get("nota") or ""),
            "porciones": porciones}


def panel_texto(spec, id_panel):
    """Un cuadro de TEXTO de JC (la metodologia de la hoja "GanBov IN", las definiciones de
    ESTRATO / ESTABLECIMIENTO / UP de las hojas de Estratos): titulo, parrafos y la cita de
    donde sale. Literal del spec; el build no compone nada.

    Cada parrafo puede traer `items` (las vinetas ">" que JC escribe en su metodologia) y
    `aparte: true` (el titulo en su propio renglon, como en su cuadro de texto)."""
    declarado = spec["paneles"][id_panel]
    parrafos = []
    for p in declarado["parrafos"]:
        parrafo = {"titulo": p.get("titulo", ""), "texto": limpiar(p.get("texto") or "")}
        if p.get("items"):
            parrafo["items"] = [limpiar(i) for i in p["items"]]
        if p.get("aparte"):
            parrafo["aparte"] = True
        parrafos.append(parrafo)
    return {"titulo": declarado.get("titulo", ""), "subtitulo": declarado.get("subtitulo", ""),
            "pie": declarado["fuente"], "parrafos": parrafos}


def panel_tabla_fija(spec, id_panel):
    """Una TABLA escrita en el spec (`fija-*`): texto de JC que en su hoja vive en celdas y no
    sale de ninguna base. Es el caso de las equivalencias entre categorias bovinas y bubalinas
    y de la clasificacion por kilos vivos de la Resolucion 470/2012 ("GanBuba ST", celdas
    BU64:BW71 y BW78:BX118). Se transcribe literal; no se actualiza con los Excels."""
    declarado = spec["paneles"][id_panel]

    def tabla(decl):
        filas = []
        for fila in decl["filas"]:
            if isinstance(fila, dict):
                filas.append({"celdas": [limpiar(str(c)) for c in fila["celdas"]],
                              **({"actual": True} if fila.get("resaltada") else {})})
            else:
                filas.append({"celdas": [limpiar(str(c)) for c in fila]})
        return {"columnas": [{"etiqueta": c, "num": False} for c in decl["columnas"]],
                "filas": filas}

    salida = {"titulo": declarado.get("titulo", ""), "subtitulo": declarado.get("subtitulo", ""),
              "pie": declarado["fuente"], "nota": limpiar(declarado.get("nota") or "")}
    # `tablas`: varias tablas en el mismo cuadro, una debajo de la otra, cada una con su
    # titulo (las equivalencias y la clasificacion por kilos de bubalinos).
    if declarado.get("tablas"):
        salida["bloques"] = [dict(tabla(t), titulo=t["titulo"]) for t in declarado["tablas"]]
    else:
        salida.update(tabla(declarado))
    return salida


def _cociente(ctx, anio, geo, numerador, denominador):
    """Una relacion entre categorias del stock, recalculada desde las cabezas: nunca se
    promedian los cocientes de los departamentos para sacar el de la provincia."""
    def suma(categorias):
        valores = [_cab(ctx, anio, c, geo=geo) for c in categorias]
        return sum(v for v in valores if v is not None) if any(
            v is not None for v in valores) else None
    arriba, abajo = suma(numerador), suma(denominador)
    return arriba / abajo if arriba is not None and abajo else None


def panel_stock_relaciones(ctx, spec, anio, pie):
    """Relaciones entre categorias del stock, provincia y departamentos (hoja "GanBov IN")."""
    declarado = spec["paneles"]["tabla-relaciones"]
    relaciones = declarado["relaciones"]
    columnas = ([{"etiqueta": declarado["encabezado_geo"], "num": False}]
                + [{"etiqueta": r["etiqueta"], "num": True} for r in relaciones])

    def fila(rotulo, geo):
        return [rotulo] + [pr.fmt_numero(v, 2) if v is not None else "S/D"
                           for v in (_cociente(ctx, anio, geo, r["numerador"], r["denominador"])
                                     for r in relaciones)]

    filas = [{"celdas": fila(declarado["rotulo_total"], None), "actual": True}]
    for geo in sorted(ctx.hechos.deptos_con_stock(anio),
                      key=lambda g: pr.clave_alfabetica(ctx.hechos.nombre[g])):
        filas.append({"geo": geo, "celdas": fila(ctx.hechos.nombre[geo], geo)})
    return {"titulo": titulo_literal(declarado["titulo"], anio=str(anio)),
            "subtitulo": declarado["subtitulo"], "pie": pie,
            "nota": limpiar(declarado.get("nota") or ""),
            "columnas": columnas, "filas": filas}


def imagenes_de_paneles(tableros):
    """Las imagenes que declaran los cuadros `imagen-*`, las `figuras` de los `destacados-*` y
    las miniaturas fijas de las tarjetas `accesos-*` (portada de AgroClima), para copiarlas."""
    rutas = set()
    for tablero in tableros:
        for id_panel, declarado in (tablero["spec"].get("paneles") or {}).items():
            if id_panel.startswith("imagen-") and isinstance(declarado, dict):
                rutas.add(declarado["imagen"])
            if id_panel.startswith("destacados-") and isinstance(declarado, dict):
                # Los "Destacados" de la portada de Ganaderia no traen imagenes (son anillos).
                rutas.update(f["imagen"] for f in declarado.get("figuras") or [])
            # Las tarjetas de acceso con miniatura fija (`miniatura: imagen`).
            if id_panel.startswith("accesos-") and isinstance(declarado, dict):
                rutas.update(t["imagen"] for t in declarado["tarjetas"]
                             if t.get("miniatura") == "imagen")
                for t in declarado["tarjetas"]:
                    if t.get("miniatura") == "imagenes":
                        rutas.update(t["imagenes"])
    return sorted(rutas)


# Los cuadros que sabe armar el tablero de stock, por id de panel. Cada spec elige cuales van
# (y en que lugar) en `paneles.orden`: bovinos lleva seis, equinos suma el de estratos, etc.
PANELES_STOCK = {
    "mapa": lambda ctx, spec, anio, pie: panel_mapa_stock(ctx, spec, anio, pie),
    "tabla-departamentos": lambda ctx, spec, anio, pie:
        panel_stock_tabla_departamentos(ctx, spec, anio, pie),
    "evolucion-total": lambda ctx, spec, anio, pie:
        panel_stock_barras_total(ctx, spec, anio, pie),
    "tabla-evolucion": lambda ctx, spec, anio, pie:
        panel_stock_tabla_evolucion(ctx, spec, anio, pie),
    "evolucion-categorias": lambda ctx, spec, anio, pie:
        panel_stock_barras_categorias(ctx, spec, anio, pie),
    "tabla-departamento-anios": lambda ctx, spec, anio, pie:
        panel_stock_tabla_departamento_anios(ctx, spec, anio, pie),
    "tabla-estratos": lambda ctx, spec, anio, pie:
        panel_stock_tabla_estratos(ctx, spec, anio, pie),
    "tabla-departamento-estratos": lambda ctx, spec, anio, pie:
        panel_stock_tabla_departamento_estratos(ctx, spec, anio, pie),
    "anillo-departamentos": panel_stock_anillo_departamentos,
    "evolucion-vs-otra": lambda ctx, spec, anio, pie:
        panel_stock_contra_otra_base(ctx, spec, anio, pie),
    "tabla-relaciones": lambda ctx, spec, anio, pie:
        panel_stock_relaciones(ctx, spec, anio, pie),
    "anillo-estratos": lambda ctx, spec, anio, pie: panel_stock_anillo_estratos(
        ctx, spec, anio, "anillo-estratos", "cabezas", "cabezas", pie),
    "anillo-estratos-up": lambda ctx, spec, anio, pie: panel_stock_anillo_estratos(
        ctx, spec, anio, "anillo-estratos-up", "renspas", "UP", pie),
    "tabla-faena": lambda ctx, spec, anio, pie:
        panel_stock_tabla_faena(ctx, spec, anio, pie),
    "precios-faena-1": lambda ctx, spec, anio, pie:
        panel_stock_precios_faena(ctx, spec, "precios-faena-1", pie),
    "precios-faena-2": lambda ctx, spec, anio, pie:
        panel_stock_precios_faena(ctx, spec, "precios-faena-2", pie),
}


def construir_tablero_stock(ctx, spec):
    """El tablero de stock de una especie (bovinos y las otras de la maqueta de ganaderia).

    El unico filtro es el anio (y el departamento, que se elige con un clic en el mapa): la
    clave del combo es solo el anio. Un stock NUNCA se analiza separando categorias (JC,
    13-oct-2026: "JAMAS SE PUEDE ANALIZAR UN STOCK SEPARANDO LAS CATEGORIAS"): las categorias
    se ven solo juntas, en las tablas completas y en las barras apiladas.
    """
    verificar_stock_sin_categoria(spec)
    anios = anios_de_la_pagina(ctx, spec)
    if not anios:
        raise pr.ErrorDeProtocolo("El tablero %s no tiene ningun anio con datos para su periodo"
                                  % spec["slug_vista"])
    filtros = [s_filtro_anio(ctx, anios)]
    tablero = tablero_base(ctx, spec, filtros)
    pie = ctx.pie(spec)
    ids = [p["id"] for p in spec["paneles"]["orden"]]
    desconocidos = [i for i in ids if i not in PANELES_STOCK
                    and not i.startswith(("imagen-", "texto-", "cifras-", "fija-",
                                          "anillo-fijo-"))]
    if desconocidos:
        raise pr.ErrorDeProtocolo("El tablero %s pide paneles que el stock no sabe armar: %s"
                                  % (spec["slug_vista"], desconocidos))
    imagenes = {i: panel_imagen(spec, i) for i in ids if i.startswith("imagen-")}
    imagenes.update({i: panel_texto(spec, i) for i in ids if i.startswith("texto-")})
    imagenes.update({i: panel_cifras(ctx, spec, i) for i in ids if i.startswith("cifras-")})
    imagenes.update({i: panel_tabla_fija(spec, i) for i in ids if i.startswith("fija-")})
    imagenes.update({i: panel_anillo_fijo(ctx, spec, i) for i in ids
                     if i.startswith("anillo-fijo-")})
    for anio in anios:
        tablero["combos"][str(anio)] = {
            "kpis": indicadores_stock(ctx, spec, anio),
            "paneles": {i: imagenes[i] if i in imagenes
                        else PANELES_STOCK[i](ctx, spec, anio, pie) for i in ids},
        }
    if (spec["paneles"].get("mapa") or {}).get("click_departamento") == EN_LA_MISMA_VISTA:
        tablero["capa_departamental"] = capa_departamental_stock(ctx, spec, anios, pie)
    return tablero


def verificar_stock_sin_categoria(spec):
    """Un tablero de stock (o de vacunacion) no puede declarar un filtro de categoria ni una
    comparacion: corta la corrida, como cualquier layout mal declarado.

    JC, 13-oct-2026: "JAMAS SE PUEDE ANALIZAR UN STOCK SEPARANDO LAS CATEGORIAS". El unico
    selector de sus hojas de ganaderia es el departamento. Las categorias se ven solo juntas
    (tabla completa, barras apiladas); los KPIs o cuadros que JC dibuja el mismo con una
    categoria (vacunaciones, indicadores) se declaran con la categoria FIJA, no con un filtro.
    """
    slug = spec.get("slug_vista") or spec.get("id")
    filtros = [f.get("id") for f in spec.get("filtros") or []]
    if "categoria" in filtros:
        raise pr.ErrorDeProtocolo(
            "El tablero de stock %s declara un filtro `categoria`. Un stock nunca se analiza "
            "separando categorias (JC, 13-oct-2026): el unico selector es el departamento "
            "(clic en el mapa) y el anio. Ver tableros/CLAUDE.md." % slug)
    otros = [f for f in filtros if f != "anio"]
    if otros:
        raise pr.ErrorDeProtocolo(
            "El tablero de stock %s declara filtros que el motor de stock no sabe atender: %s. "
            "Solo lleva `anio`." % (slug, otros))
    comparan = sorted(i for i, d in (spec.get("paneles") or {}).items()
                      if isinstance(d, dict) and d.get("comparacion"))
    if comparan or spec.get("cruzar_datos"):
        raise pr.ErrorDeProtocolo(
            "El tablero de stock %s declara una comparacion (%s). En stock no se comparan "
            "categorias ni se cruzan datos en el zoom (JC, 13-oct-2026)."
            % (slug, ", ".join(comparan) or "cruzar_datos"))


# ==========================================================================
# Ganaderia · MOVIMIENTOS (DTE) por especie: hoja "GanBov DTE" de la maqueta
# ==========================================================================
# Bovinos (base 85) y equinos (base 230, "MISMA ESTRUCTURA Y ORGANIZACION QUE TODOS LOS DTE
# ANIMALES"). Los cuatro universos son los de `_comunes-base-85` (pipeline/hacienda.py):
# totales sin introduccion, internos, extraccion e introduccion. Contra la planilla de JC dan
# exacto (2025: 966.161 cabezas y 27.844 DTE en total, 391.248 internos, 574.913 de
# extraccion, 489.284 de introduccion).
#
# Lo que va por PROVINCIA de destino y de origen es material reservado (navegacion.yaml,
# `privadas`): se arma en su propia pagina con `reservado: true` y no sale al sitio publicado.

RECORTES_MOV = [("totales_sin_introduccion", "Movimientos totales (sin introducción)"),
                ("internos", "Movimientos internos (dentro de la provincia)"),
                ("extraccion", "Movimientos cabezas salidas de la provincia (extracción)"),
                ("introduccion", "Movimientos cabezas entradas a la provincia (introducción)")]


def _recortes_con_rotulo(declarado):
    """Los cuatro universos con el rotulo de su franja: el que escribe JC en su tabla
    (`rotulos_franja` en el spec) o el generico."""
    propios = declarado.get("rotulos_franja") or {}
    return [(r, propios.get(r, t)) for r, t in RECORTES_MOV]


class ContextoMovimientos(ContextoStock):
    """El contexto de los tableros de movimientos (`_comunes-movimientos-<especie>.yaml`)."""

    def __init__(self, con, familia):
        self.protocolo = pr.cargar_protocolo()
        self.comunes = pr.cargar_comunes(familia)
        self.theme = pr.cargar_theme()
        self.navegacion = pr.cargar_yaml(os.path.join(DIR_SITE, "navegacion.yaml"))
        self.hechos = hac.Hacienda(con, self.comunes["mart"], self.comunes["especie"],
                                   bool(self.comunes.get("total_desde_componentes")))
        self.colores = pr.Colores(self.protocolo, self.comunes, self.theme)
        cat = self.comunes["categorias"]
        self.agregado = "Total"
        presentes = {k[2] for k in self.hechos.anual if k[3] == "cabezas"}
        # `juntar`: una columna de JC que en la base son dos categorias ("Burros/asnos" de la
        # hoja "GanEquiDTE": la base 230 los separa). Se suman al leer, nunca en el mart.
        self.juntar = cat.get("juntar") or {}
        self.categorias = [c for c in cat["orden"]
                           if c in presentes or any(p in presentes
                                                    for p in self.juntar.get(c, []))]
        self.etiqueta_categoria = cat.get("etiquetas") or {}
        self.color_categoria = self.colores.por_categoria(self.categorias, respetar_orden=True)
        ventana = self.comunes["tiempo"]["ventana_anios"]
        self.anios = [a for a in self.hechos.anios if ventana["desde"] <= a <= ventana["hasta"]]
        self.anio_parcial = self.comunes["tiempo"].get("anio_parcial")
        self.anios_cerrados = [a for a in self.anios if a != self.anio_parcial]
        self.anio_defecto = self.anios_cerrados[-1]
        # Los recortes que la base trae: equinos no tiene introduccion (base 230, solo salidas).
        self.recortes = [r for r, _ in RECORTES_MOV
                         if any(k[0] == r for k in self.hechos.anual)]
        self.relaciones = {}

    def rotulo_anio(self, anio):
        return "%d*" % anio if anio == self.anio_parcial else str(anio)

    def cat_texto(self, categoria):
        return self.etiqueta_categoria.get(categoria, categoria)


def _mov(ctx, recorte, anio, categoria, medida, geo=None):
    """Un universo de movimientos en la provincia o en un departamento. La introduccion de un
    departamento es la que ENTRO a el; los otros tres, lo que SALIO de el."""
    h = ctx.hechos
    partes = getattr(ctx, "juntar", {}).get(categoria)
    if partes:
        valores = [_mov(ctx, recorte, anio, p, medida, geo) for p in partes]
        return sum(v for v in valores if v is not None) if any(
            v is not None for v in valores) else None
    if not geo:
        valor = h.total_anual(recorte, anio, categoria, medida)
    elif recorte == "introduccion":
        valor = h.total_depto_destino(anio, geo, categoria, medida)
        # Un departamento al que no entro nada desde otra provincia tiene introduccion CERO,
        # no "sin dato": la base trae el departamento de destino de todas las entradas
        # (13-oct-2026; antes salia S/D en porcinos con Juan F. Ibarra elegido).
        if valor is None and h.total_anual(recorte, anio, categoria, medida) is not None:
            valor = 0.0
    else:
        valor = h.total_depto(recorte, anio, geo, categoria, medida)
    # En una base con la categoria LONG (porcinos), que una categoria no tenga fila quiere
    # decir que no hubo movimientos de ella: es CERO (se dibuja con guion), no un dato que la
    # fuente no informo. Solo si el total de ese mismo corte existe.
    if (valor is None and h.total_desde_componentes and medida == "cabezas"
            and categoria != ctx.agregado
            and _mov(ctx, recorte, anio, ctx.agregado, medida, geo) is not None):
        return 0.0
    return valor


def _nota_parcial(ctx):
    if not ctx.anio_parcial:
        return ""
    return "(*) %d parcial: datos hasta el último mes informado por la fuente." % ctx.anio_parcial


def indicadores_movimientos(ctx, spec, anio, geo=None):
    previo = anio - 1 if (anio != ctx.anio_parcial and (anio - 1) in ctx.anios) else None
    salida = []
    for decl in spec["indicadores"]:
        medida = decl.get("medida", "cabezas")
        if decl.get("provincia_lider"):
            # La provincia que MAS recibe (extraccion) o MAS manda (introduccion), con su
            # volumen: "Extracción a Santa Fe 157.595 cab" / "Introducción de Chaco 123.836
            # cab" de la hoja "GanBov DTE". Comparacion entre provincias publicada por
            # decision del 13-oct-2026 (Francisco OK). Es un ranking: sigue provincial aunque
            # haya un departamento elegido, como los KPIs que nombran un departamento.
            recorte = decl["recorte"]
            candidatos = [(ctx.hechos.total_contraparte(recorte, anio, n, ctx.agregado, medida),
                           n) for n in ctx.hechos.contrapartes.get(recorte, [])]
            candidatos = sorted([(v, n) for v, n in candidatos if v],
                                key=lambda t: (-t[0], pr.clave_alfabetica(t[1])))
            if not candidatos:
                salida.append(indicador(decl["etiqueta"].replace(" {provincia}", ""), None,
                                        decl.get("unidad", "cab"), medida, None, None))
                continue
            valor, nombre = candidatos[0]
            salida.append(indicador(decl["etiqueta"].replace("{provincia}", nombre), valor,
                                    decl.get("unidad", "cab"), medida, None, None,
                                    formato=lambda v: (pr.fmt_numero(v, 0), "")))
            continue
        valor = _mov(ctx, decl["recorte"], anio, ctx.agregado, medida, geo)
        anterior = _mov(ctx, decl["recorte"], previo, ctx.agregado, medida, geo) if previo else None
        salida.append(indicador(decl["etiqueta"], valor, decl.get("unidad", "cab"), medida,
                                anterior, previo, formato=lambda v: (pr.fmt_numero(v, 0), "")))
    return salida


def panel_mov_mapa(ctx, spec, anio, pie):
    """Los departamentos pintados por las cabezas que SALIERON de cada uno (totales)."""
    declarado = spec["paneles"]["mapa"]
    hechos = ctx.hechos
    deptos, con_dato = [], []
    for geo in hechos.deptos:
        valor = _mov(ctx, "totales_sin_introduccion", anio, ctx.agregado, "cabezas", geo)
        deptos.append({"id": geo, "nombre": hechos.nombre[geo], "v": valor})
        if valor is not None:
            con_dato.append(valor)
    if not con_dato:
        return panel_vacio(declarado["titulo"], "No hay movimientos en el año elegido.")
    escala = pr.quintiles(con_dato)
    rampa = ctx.colores.rampa("cabezas")
    for fila in deptos:
        fila["color"] = (ctx.colores.sin_dato if fila["v"] is None else
                         rampa[min(pr.clase_de(fila["v"], escala["cortes"]), len(rampa)) - 1])
        fila["t"] = ctx.texto(fila["v"]) if fila["v"] is not None else "S/D"
    total = _mov(ctx, "totales_sin_introduccion", anio, ctx.agregado, "cabezas")
    return {
        "titulo": declarado["titulo"],
        "subtitulo": ctx.subtitulo_unidad("cabezas"),
        "pie": pie,
        "geojson": GEOJSON,
        "accion": declarado.get("rotulo_accion"),
        "accion_con_departamento": (declarado.get("seleccion_departamento") or {}).get(
            "rotulo_cambiar"),
        "selecciona": declarado.get("click_departamento") == EN_LA_MISMA_VISTA,
        "ficha": None,
        "rotulos": bool(declarado.get("rotulos_departamento")),
        "aspecto": aspecto_mapa(), "relacion": relacion_mapa(),
        "deptos": deptos,
        "unidad": "cabezas",
        "escala": escala_del_panel_mapa(ctx, deptos, escala, rampa, "cabezas"),
        "total": "Total provincial: %s cabezas" % ctx.texto(total),
    }


def _columnas_mov(ctx, primera):
    return ([{"etiqueta": primera, "num": False},
             {"etiqueta": "DTE", "num": True},
             {"etiqueta": ctx.comunes.get("encabezado_total", "Total Cab"), "num": True}]
            + [{"etiqueta": ctx.cat_texto(c), "num": True} for c in ctx.categorias])


def _celdas_mov(ctx, rotulo, recorte, anio, geo):
    dte = _mov(ctx, recorte, anio, ctx.agregado, "documentos", geo)
    return ([rotulo, _celda_cab(ctx, dte),
             _celda_cab(ctx, _mov(ctx, recorte, anio, ctx.agregado, "cabezas", geo))]
            + [_celda_cab(ctx, _mov(ctx, recorte, anio, c, "cabezas", geo))
               for c in ctx.categorias])


def _titulo_departamental(ctx, declarado, geo, anio, **valores):
    """El titulo de un cuadro recortado a un departamento. Si el spec declara
    `titulo_departamento` (sin "Totales provincia", que con un departamento elegido se
    contradice: JC, "GanBov DTE"), es esa plantilla; si no, el de la provincia + " - Dto X"."""
    if geo and declarado.get("titulo_departamento"):
        return titulo_literal(declarado["titulo_departamento"],
                              departamento=ctx.hechos.nombre[geo],
                              anio=ctx.rotulo_anio(anio) if anio else "", **valores)
    return _con_departamento(ctx, titulo_literal(declarado["titulo"], **valores), geo)


def panel_mov_tabla_tipos(ctx, spec, anio, pie, geo=None):
    """Movimientos por tipo, categoria y DTE, un bloque por universo y un anio por fila.

    Con un departamento elegido muestra SOLO el anio elegido (JC, "GanBov DTE" E121: "Datos
    de los movimientos igual que en la actual (SOLO 2025)")."""
    declarado = spec["paneles"]["tabla-tipos"]
    anios = [anio] if geo else ctx.anios
    bloques = []
    for recorte, titulo in _recortes_con_rotulo(declarado):
        if recorte not in ctx.recortes:
            continue
        filas = [{"celdas": _celdas_mov(ctx, ctx.rotulo_anio(a), recorte, a, geo),
                  "actual": a == anio and not geo} for a in anios]
        bloques.append({"titulo": titulo, "columnas": _columnas_mov(ctx, "Año"),
                        "filas": filas})
    return {
        "titulo": _titulo_departamental(ctx, declarado, geo, anio, desde=str(ctx.anios[0]),
                                        hasta=str(ctx.anios[-1])),
        "subtitulo": "En cabezas y documentos (DTE)",
        "pie": pie,
        "nota": " ".join(t for t in (_nota_parcial(ctx), limpiar(declarado.get("nota") or ""))
                         if t),
        "bloques": bloques,
    }


def panel_mov_tabla_balance(ctx, spec, anio, pie, geo=None):
    """Extraccion menos introduccion, por categoria y anio cerrado. Negativo = entra mas.
    Con un departamento elegido, solo el anio elegido (como la tabla por tipo)."""
    declarado = spec["paneles"]["tabla-balance"]
    columnas = ([{"etiqueta": "Año", "num": False},
                 {"etiqueta": ctx.comunes.get("encabezado_total", "Total Cab"), "num": True}]
                + [{"etiqueta": ctx.cat_texto(c), "num": True} for c in ctx.categorias])
    filas = []
    for a in ([anio] if geo else ctx.anios_cerrados):
        celdas = [str(a)]
        for c in [ctx.agregado] + ctx.categorias:
            ext = _mov(ctx, "extraccion", a, c, "cabezas", geo)
            intr = _mov(ctx, "introduccion", a, c, "cabezas", geo)
            # El SIGNO es el de los numeros de JC y no el de su titulo: el titulo dice
            # "extraccion - introduccion" pero su tabla da introduccion - extraccion (2022:
            # -168.296 en el total, +64.676 en terneros). Negativo = salieron mas de las que
            # entraron. La inconsistencia queda anotada en el spec para que JC la resuelva.
            celdas.append("S/D" if ext is None and intr is None else
                          pr.fmt_numero((intr or 0.0) - (ext or 0.0), 0))
        filas.append({"celdas": celdas, "actual": a == anio and not geo})
    return {
        "titulo": _titulo_departamental(ctx, declarado, geo, anio,
                                        desde=str(ctx.anios_cerrados[0]),
                                        hasta=str(ctx.anios_cerrados[-1])),
        "subtitulo": ctx.subtitulo_unidad("cabezas"),
        "pie": pie,
        "nota": limpiar(declarado.get("nota") or ""),
        "columnas": columnas,
        "filas": filas,
    }


def panel_mov_tabla_departamentos(ctx, spec, anio, pie):
    """Movimientos totales del anio por departamento de origen, con DTE y categorias."""
    declarado = spec["paneles"]["tabla-departamentos"]
    hechos = ctx.hechos
    recorte = "totales_sin_introduccion"
    filas = [{"celdas": _celdas_mov(ctx, declarado["rotulo_total"], recorte, anio, None),
              "actual": True}]
    for geo in sorted(hechos.deptos_con_movimiento(recorte),
                      key=lambda g: pr.clave_alfabetica(hechos.nombre[g])):
        if _mov(ctx, recorte, anio, ctx.agregado, "cabezas", geo) is None:
            continue
        filas.append({"geo": geo,
                      "celdas": _celdas_mov(ctx, hechos.nombre[geo], recorte, anio, geo)})
    return {
        "titulo": titulo_literal(declarado["titulo"], anio=ctx.rotulo_anio(anio)),
        "subtitulo": "En cabezas y documentos (DTE)",
        "pie": pie,
        "nota": _nota_parcial(ctx) if anio == ctx.anio_parcial else "",
        "columnas": _columnas_mov(ctx, "Departamento"),
        "filas": filas,
    }


def _anillo(ctx, titulo, partes, total, pie, subtitulo, nota=""):
    colores = ctx.colores.por_categoria([n for n, _ in partes], respetar_orden=True)
    centro, prefijo = pr.fmt_compacto(total)
    return {"titulo": titulo, "subtitulo": subtitulo, "pie": pie,
            "centro": centro, "centro_unidad": (prefijo + " cabezas").strip(),
            "centro_nota": "total", "nota": nota,
            "porciones": [_porcion(ctx, n, v, total, colores[n], "cabezas") for n, v in partes]}


def _top_y_resto(valores, cuantos, rotulo="Resto"):
    valores = sorted([(n, v) for n, v in valores if v],
                     key=lambda t: (-t[1], pr.clave_alfabetica(t[0])))
    partes = valores[:cuantos]
    resto = sum(v for _, v in valores[cuantos:])
    if resto:
        partes.append((rotulo, resto))
    return partes, sum(v for _, v in valores)


def panel_mov_anillo_categorias(ctx, spec, anio, pie, geo=None):
    declarado = spec["paneles"]["anillo-categorias"]
    titulo = _con_departamento(ctx, titulo_literal(declarado["titulo"],
                                                   anio=ctx.rotulo_anio(anio)), geo)
    partes = [(ctx.cat_texto(c), _mov(ctx, "totales_sin_introduccion", anio, c, "cabezas", geo))
              for c in ctx.categorias]
    partes = [(n, v) for n, v in partes if v]
    if not partes:
        return panel_vacio(titulo, "No hay movimientos en el año elegido.")
    return _anillo(ctx, titulo, partes, sum(v for _, v in partes), pie,
                   ctx.subtitulo_unidad("cabezas"))


def panel_mov_anillo_departamentos(ctx, spec, anio, pie):
    declarado = spec["paneles"]["anillo-departamentos"]
    titulo = titulo_literal(declarado["titulo"], anio=ctx.rotulo_anio(anio))
    hechos = ctx.hechos
    partes, total = _top_y_resto(
        [(hechos.nombre[g], _mov(ctx, "totales_sin_introduccion", anio, ctx.agregado,
                                 "cabezas", g)) for g in hechos.deptos],
        int(declarado.get("cuantos", 5)))
    if not partes:
        return panel_vacio(titulo, "No hay movimientos en el año elegido.")
    return _anillo(ctx, titulo, partes, total, pie, ctx.subtitulo_unidad("cabezas"))


def panel_mov_tabla_provincias(ctx, spec, anio, pie, id_panel, recorte):
    """RESERVADO: extraccion por provincia de destino / introduccion por provincia de origen."""
    declarado = spec["paneles"][id_panel]
    hechos = ctx.hechos
    nombres = [n for n in hechos.contrapartes.get(recorte, [])
               if hechos.total_contraparte(recorte, anio, n, ctx.agregado, "cabezas")]
    titulo = titulo_literal(declarado["titulo"], anio=ctx.rotulo_anio(anio))
    if not nombres:
        return panel_vacio(titulo, "No hay movimientos en el año elegido.")

    def celdas(rotulo, nombre):
        valor = (lambda c, m: hechos.total_anual(recorte, anio, c, m)) if nombre is None else \
            (lambda c, m: hechos.total_contraparte(recorte, anio, nombre, c, m))
        return ([rotulo, _celda_cab(ctx, valor(ctx.agregado, "documentos")),
                 _celda_cab(ctx, valor(ctx.agregado, "cabezas"))]
                + [_celda_cab(ctx, valor(c, "cabezas")) for c in ctx.categorias])

    filas = [{"celdas": celdas(n, n)} for n in sorted(nombres, key=pr.clave_alfabetica)]
    filas.append({"celdas": celdas("Totales", None), "actual": True})
    return {"titulo": titulo, "subtitulo": "En cabezas y documentos (DTE)", "pie": pie,
            "columnas": _columnas_mov(ctx, declarado["encabezado"]), "filas": filas}


def panel_mov_anillo_provincias(ctx, spec, anio, pie, id_panel, recorte):
    declarado = spec["paneles"][id_panel]
    hechos = ctx.hechos
    titulo = titulo_literal(declarado["titulo"], anio=ctx.rotulo_anio(anio))
    partes, total = _top_y_resto(
        [(n, hechos.total_contraparte(recorte, anio, n, ctx.agregado, "cabezas"))
         for n in hechos.contrapartes.get(recorte, [])], int(declarado.get("cuantos", 4)))
    if not partes:
        return panel_vacio(titulo, "No hay movimientos en el año elegido.")
    return _anillo(ctx, titulo, partes, total, pie, ctx.subtitulo_unidad("cabezas"))


PANELES_MOVIMIENTOS = {
    "mapa": lambda ctx, spec, anio, pie: panel_mov_mapa(ctx, spec, anio, pie),
    "tabla-tipos": lambda ctx, spec, anio, pie: panel_mov_tabla_tipos(ctx, spec, anio, pie),
    "tabla-balance": lambda ctx, spec, anio, pie: panel_mov_tabla_balance(ctx, spec, anio, pie),
    "tabla-departamentos": panel_mov_tabla_departamentos,
    "anillo-categorias": lambda ctx, spec, anio, pie:
        panel_mov_anillo_categorias(ctx, spec, anio, pie),
    "anillo-departamentos": panel_mov_anillo_departamentos,
    "tabla-provincias-destino": lambda ctx, spec, anio, pie: panel_mov_tabla_provincias(
        ctx, spec, anio, pie, "tabla-provincias-destino", "extraccion"),
    "anillo-provincias-destino": lambda ctx, spec, anio, pie: panel_mov_anillo_provincias(
        ctx, spec, anio, pie, "anillo-provincias-destino", "extraccion"),
    "tabla-provincias-origen": lambda ctx, spec, anio, pie: panel_mov_tabla_provincias(
        ctx, spec, anio, pie, "tabla-provincias-origen", "introduccion"),
    "anillo-provincias-origen": lambda ctx, spec, anio, pie: panel_mov_anillo_provincias(
        ctx, spec, anio, pie, "anillo-provincias-origen", "introduccion"),
}


def construir_tablero_movimientos(ctx, spec):
    filtro = {"id": "anio", "etiqueta": "Año", "zona": "periodo",
              "opciones": [{"v": str(a), "t": ctx.rotulo_anio(a), "corto": str(a)[2:]}
                           for a in ctx.anios],
              "defecto": str(ctx.anio_defecto)}
    tablero = tablero_base(ctx, spec, [filtro])
    pie = ctx.pie(spec)
    ids = [p["id"] for p in spec["paneles"]["orden"]]
    desconocidos = [i for i in ids if i not in PANELES_MOVIMIENTOS]
    if desconocidos:
        raise pr.ErrorDeProtocolo("El tablero %s pide paneles que movimientos no sabe armar: %s"
                                  % (spec["slug_vista"], desconocidos))
    for anio in ctx.anios:
        tablero["combos"][str(anio)] = {
            "kpis": indicadores_movimientos(ctx, spec, anio),
            "paneles": {i: PANELES_MOVIMIENTOS[i](ctx, spec, anio, pie) for i in ids},
        }
    if (spec["paneles"].get("mapa") or {}).get("click_departamento") == EN_LA_MISMA_VISTA:
        # Lo que cambia con un departamento: la banda de KPIs y el anillo por categoria (por
        # anio), y las dos tablas por tipo y de balance, que son toda la serie y van una vez.
        # Desde el 13-oct-2026 las dos tablas van por anio y con SOLO el anio elegido (JC,
        # "GanBov DTE" E121: "Datos de los movimientos igual que en la actual (SOLO 2025)").
        # El anillo de departamentos de origen no cambia ni se muestra: JC lo excluye ("salvo
        # la departamental", E122) y el spec lo marca `solo_provincia`.
        capa = {}
        for geo in ctx.hechos.deptos_con_movimiento("totales_sin_introduccion"):
            combos, claves = {}, []
            for anio in ctx.anios:
                paneles = {}
                if "anillo-categorias" in ids:
                    paneles["anillo-categorias"] = panel_mov_anillo_categorias(
                        ctx, spec, anio, pie, geo)
                if "tabla-tipos" in ids:
                    paneles["tabla-tipos"] = panel_mov_tabla_tipos(ctx, spec, anio, pie, geo)
                if "tabla-balance" in ids and anio in ctx.anios_cerrados:
                    paneles["tabla-balance"] = panel_mov_tabla_balance(ctx, spec, anio, pie, geo)
                elif "tabla-balance" in ids:
                    paneles["tabla-balance"] = panel_vacio(
                        spec["paneles"]["tabla-balance"]["titulo"].split(" - años")[0],
                        "%d es un año parcial: el balance se calcula con años cerrados."
                        % anio)
                combos[str(anio)] = {"kpis": indicadores_movimientos(ctx, spec, anio, geo),
                                     "paneles": paneles}
                if _mov(ctx, "totales_sin_introduccion", anio, ctx.agregado, "cabezas", geo):
                    claves.append(str(anio))
            capa[geo] = {"nombre": ctx.hechos.nombre[geo], "combos": combos,
                         "claves": sorted(claves)}
        tablero["capa_departamental"] = capa
    return tablero


# ==========================================================================
# Ganaderia · Bovinos · PRODUCCION DE LECHE: hoja "GanBov LACT" de la maqueta
# ==========================================================================
# Bases 184 (cuenca lechera), 185 (precio por litro), 186 (precio por kg de solidos utiles),
# 188 (grasa y proteina por provincia) y 194 (precio por kg de proteina), mas la 152 para el
# mapa de los tambos. Las cuentas de litros y VBP son las de JC (pipeline/lecheria.py) y su
# banda de 2025 da exacta.

MESES_CORTOS_LECHE = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sept", "oct",
                      "nov", "dic"]


class ContextoLeche(ContextoStock):
    def __init__(self, con, familia):
        self.protocolo = pr.cargar_protocolo()
        self.comunes = pr.cargar_comunes(familia)
        self.theme = pr.cargar_theme()
        self.navegacion = pr.cargar_yaml(os.path.join(DIR_SITE, "navegacion.yaml"))
        self.colores = pr.Colores(self.protocolo, self.comunes, self.theme)
        self.leche = lec.Lecheria(con, self.comunes["provincia"], self.comunes["nacional"])
        self.tambos = stk.StockEspecie(con, {"principal": self.comunes["mapa"]["mart"]})
        self.hechos = self.tambos
        self.agregado = "Total"
        desde = self.comunes["tiempo"]["ventana"]["desde"]
        self.meses = [(a, m) for a, m in self.leche.meses
                      if (a, m) >= (desde["anio"], desde["mes"])]
        # Los anios del selector (los KPIs): los que tienen los doce meses, mas el en curso.
        self.anios = sorted({a for a, _ in self.leche.meses
                             if len(self.leche.meses_del_anio(a)) == 12})
        ultimo = self.leche.meses[-1][0]
        self.anio_parcial = ultimo if len(self.leche.meses_del_anio(ultimo)) < 12 else None
        if self.anio_parcial:
            self.anios.append(self.anio_parcial)
        # Ningun anio anterior a la ventana de JC: sus tablas arrancan en marzo de 2024 y un
        # chip de 2023 mostraba KPIs de un anio que no esta en ningun cuadro de la pagina.
        self.anios = [a for a in self.anios if a >= desde["anio"]]
        self.anio_defecto = [a for a in self.anios if a != self.anio_parcial][-1]
        self.relaciones = {}

    def rotulo_anio(self, anio):
        return "%d*" % anio if anio == self.anio_parcial else str(anio)

    def fuente(self, cual):
        return pr.pie_de_fuente(self.protocolo, sorted(self.leche.fuentes[cual]))


def indicadores_leche(ctx, spec, anio):
    leche = ctx.leche
    meses = leche.meses_del_anio(anio)
    litros = [leche.litros_mes(anio, m) for m in meses]
    litros = [v for v in litros if v is not None]
    vbp = [leche.vbp_mes(anio, m) for m in meses]
    vbp = [v for v in vbp if v is not None]
    precios = [leche.valor(anio, m, "precio_litro") for m in meses]
    precios = [v for v in precios if v is not None]
    entero = lambda v: (pr.fmt_numero(v, 0), "")
    valores = {
        "litros_total": (sum(litros) if litros else None, "Lts", entero),
        "litros_promedio": (sum(litros) / len(litros) if litros else None, "Lts", entero),
        "vbp": (sum(vbp) / 1e6 if vbp else None, "millones $",
                lambda v: ("$ " + pr.fmt_numero(v, 0), "")),
        "mejor_precio": (max(precios) if precios else None, "$/Lt",
                         lambda v: ("$ " + pr.fmt_numero(v, 2), "")),
    }
    salida = []
    for decl in spec["indicadores"]:
        valor, unidad, formato = valores[decl["indicador"]]
        salida.append(indicador(decl["etiqueta"], valor, unidad, decl["indicador"], None, None,
                                formato=formato))
    return salida


def _bloques_por_anio(ctx, columnas, fila_de):
    """Una tarjeta por anio (Francisco, pasturas: "separá los años por bloques")."""
    bloques = []
    for anio in sorted({a for a, _ in ctx.meses}):
        filas = [{"celdas": fila_de(a, m)} for a, m in ctx.meses if a == anio]
        bloques.append({"titulo": ctx.rotulo_anio(anio), "columnas": columnas, "filas": filas})
    return bloques


def _num(valor, decimales=0, prefijo=""):
    return "S/D" if valor is None else prefijo + pr.fmt_numero(valor, decimales)


def panel_leche_cuenca(ctx, spec, pie):
    declarado = spec["paneles"]["tabla-cuenca"]
    leche = ctx.leche
    columnas = [{"etiqueta": e, "num": i > 0} for i, e in enumerate(declarado["encabezados"])]

    def fila(a, m):
        return [MESES_CORTOS_LECHE[m - 1],
                _num(leche.valor(a, m, "tambos")),
                _num(leche.valor(a, m, "litros_por_tambo_dia"), 2),
                _num(leche.litros_dia(a, m), 1),
                _num(leche.litros_mes(a, m), 1),
                _num(leche.valor(a, m, "precio_litro"), 2),
                _num(leche.vbp_mes(a, m), 0, "$ ")]

    return {"titulo": declarado["titulo"], "subtitulo": declarado["subtitulo"],
            "pie": ctx.fuente("cuenca"), "nota": limpiar(declarado.get("nota") or ""),
            "bloques": _bloques_por_anio(ctx, columnas, fila)}


def panel_leche_calidad(ctx, spec, pie):
    declarado = spec["paneles"]["tabla-calidad"]
    leche = ctx.leche
    columnas = [{"etiqueta": e, "num": i > 0} for i, e in enumerate(declarado["encabezados"])]
    pct = lambda v: "S/D" if v is None else pr.fmt_numero(v, 2) + "%"

    # JC, "GanBov LACT" E113: la tabla "Combina datos de la base 184 (columnas F y G, RCS y
    # UFC) y de la 188 (columnas C e I de las hojas de Grasa y Proteína)". O sea que la grasa
    # y la proteina de SANTIAGO salen de la 188, igual que las nacionales, y no de la 184:
    # con la 188 dan exactas contra su maqueta (jun-25 3,93%, dic-25 3,66%). 13-oct-2026.
    provincia = ctx.comunes["provincia"]

    def fila(a, m):
        return [MESES_CORTOS_LECHE[m - 1],
                _num(leche.valor(a, m, "rcs"), 2),
                _num(leche.valor(a, m, "ufc"), 2),
                pct(leche.porcentaje("grasa", provincia, a, m)),
                pct(leche.porcentaje("grasa", ctx.comunes["nacional"], a, m)),
                pct(leche.porcentaje("proteína", provincia, a, m)),
                pct(leche.porcentaje("proteína", ctx.comunes["nacional"], a, m))]

    # La 184 escribe "Lechería" con tilde y la 188 sin ella: es el mismo organismo y se cita
    # una vez (la grafia con tilde).
    unicas = {}
    for fuente in sorted(leche.fuentes["cuenca"] | leche.fuentes["calidad"]):
        clave = pr.clave_alfabetica(fuente)[0]
        if clave not in unicas or fuente > unicas[clave]:
            unicas[clave] = fuente
    pie_calidad = pr.pie_de_fuente(ctx.protocolo, sorted(unicas.values()))
    return {"titulo": declarado["titulo"], "subtitulo": declarado["subtitulo"],
            "pie": pie_calidad, "nota": limpiar(declarado.get("nota") or ""),
            "bloques": _bloques_por_anio(ctx, columnas, fila)}


def panel_leche_lineas(ctx, spec, id_panel, pie):
    """Precios mensuales, una linea por serie declarada en el spec (provincia o variable)."""
    declarado = spec["paneles"][id_panel]
    leche = ctx.leche
    series, todos = [], []
    colores = ctx.colores.por_categoria([d["nombre"] for d in declarado["series"]],
                                        respetar_orden=True)
    for d in declarado["series"]:
        puntos = [leche.precio(d["variable"], d["provincia"], a, m) for a, m in ctx.meses]
        todos.extend(v for v in puntos if v is not None)
        series.append({"nombre": d["nombre"], "color": colores[d["nombre"]], "apilado": False,
                       "puntos": puntos,
                       "textos": [("$ " + pr.fmt_numero(v, 2)) if v is not None else "S/D"
                                  for v in puntos]})
    marcas = pr.marcas_eje(min(todos + [0.0]), max(todos))
    return {
        "titulo": declarado["titulo"],
        "subtitulo": declarado["subtitulo"],
        "pie": ctx.fuente("precios"),
        "nota": limpiar(declarado.get("nota") or ""),
        "x": [MESES_CORTOS_LECHE[m - 1] for a, m in ctx.meses],
        "grupos": [str(a) for a, m in ctx.meses],
        "etiquetas": ["%s %d" % (MESES_CORTOS_LECHE[m - 1], a) for a, m in ctx.meses],
        "series": series,
        "eje": {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
                "etiquetas": {clave_js(x): pr.fmt_numero(x, 0) for x in marcas["marcas"]},
                "nombre": declarado.get("eje", "$")},
    }


def panel_leche_mapa_tambos(ctx, spec, pie):
    """El mapa "Tambos": las cabezas en tambos por departamento (base 152)."""
    declarado = spec["paneles"]["mapa"]
    anio = ctx.tambos.anios_depto[-1]
    panel = panel_mapa_stock(ctx, spec, anio,
                             pr.pie_de_fuente(ctx.protocolo, sorted(ctx.tambos.fuentes)))
    if not panel.get("vacio"):
        panel["total"] = "Total en tambos %d: %s cabezas" % (
            anio, ctx.texto(ctx.tambos.total_anual(anio, ctx.agregado)))
    panel["subtitulo"] = declarado.get("subtitulo", panel.get("subtitulo"))
    # JC, celda E105: "Seleccionando el mapa lleva a página de datos de existencias DE TAMBO
    # (Feed Lot, Cuota Hilton y Tambo)". El clic navega a esa pagina con el regimen puesto; el
    # regreso es la tira de paginas, que esta siempre a la vista.
    if declarado.get("lleva_a"):
        panel["ficha"] = "%s/%s" % (PREFIJO, declarado["lleva_a"])
        panel["accion"] = declarado.get("rotulo_accion")
    return panel


def construir_tablero_leche(ctx, spec):
    filtro = {"id": "anio", "etiqueta": "Año", "zona": "periodo",
              "opciones": [{"v": str(a), "t": ctx.rotulo_anio(a), "corto": str(a)[2:]}
                           for a in ctx.anios],
              "defecto": str(ctx.anio_defecto)}
    tablero = tablero_base(ctx, spec, [filtro])
    ids = [p["id"] for p in spec["paneles"]["orden"]]
    # Los cuadros no dependen del anio elegido (son la serie de la ventana de JC): se arman
    # una vez y se comparten entre combos. Solo la banda de KPIs cambia con el anio.
    fijos = {}
    for i in ids:
        if i == "mapa":
            fijos[i] = panel_leche_mapa_tambos(ctx, spec, None)
        elif i == "tabla-cuenca":
            fijos[i] = panel_leche_cuenca(ctx, spec, None)
        elif i == "tabla-calidad":
            fijos[i] = panel_leche_calidad(ctx, spec, None)
        elif i.startswith("precios-leche"):
            fijos[i] = panel_leche_lineas(ctx, spec, i, None)
        elif i.startswith("imagen-"):
            fijos[i] = panel_imagen(spec, i)
        else:
            raise pr.ErrorDeProtocolo("El tablero %s pide el panel %s, que leche no sabe armar"
                                      % (spec["slug_vista"], i))
    for anio in ctx.anios:
        tablero["combos"][str(anio)] = {"kpis": indicadores_leche(ctx, spec, anio),
                                        "paneles": fijos}
    return tablero


# ==========================================================================
# Ganaderia · RAZAS (venta a faena, Siocarnes): hoja "GanBov RAZ" de la maqueta
# ==========================================================================
# Base 89 (bovinos; los bubalinos vienen en el mismo archivo). Lo que se vendio para faena en
# el anio, por categoria y subcategoria, por raza y por departamento de origen, mas el precio
# mensual por raza. El precio es el ponderado por los kilos de cada venta (backlog 85: JC usa
# el promedio simple y por eso su precio y su VBP no coinciden; las toneladas si, con una
# diferencia de 0,05% que viene de la version del archivo).


class _Geo:
    """Solo los nombres y los departamentos de dim_geo (para el mapa y las tablas)."""

    def __init__(self, con):
        stk.Stock._cargar_geo(self, con)


class ContextoFaena(ContextoStock):
    def __init__(self, con, familia):
        self.protocolo = pr.cargar_protocolo()
        self.comunes = pr.cargar_comunes(familia)
        self.theme = pr.cargar_theme()
        self.navegacion = pr.cargar_yaml(os.path.join(DIR_SITE, "navegacion.yaml"))
        self.colores = pr.Colores(self.protocolo, self.comunes, self.theme)
        self.faena = com.Comercializacion(con, self.comunes["mart"])
        self.geo = _Geo(con)
        self.hechos = self.geo
        self.agregado = "Total"
        meses_por_anio = {}
        for a, m in self.faena.meses:
            meses_por_anio.setdefault(a, set()).add(m)
        completos = sorted(a for a, ms in meses_por_anio.items() if len(ms) == 12)
        ultimo = max(meses_por_anio)
        self.anio_parcial = ultimo if ultimo not in completos else None
        self.anios = completos + ([self.anio_parcial] if self.anio_parcial else [])
        self.anio_defecto = completos[-1]
        grupos = self.comunes.get("grupos") or {"etiquetas": {}}
        self.etiqueta_grupo = grupos["etiquetas"]
        self.orden_grupos = list(grupos["etiquetas"])
        self.sin_detalle = set(grupos.get("sin_detalle") or [])
        self.etiqueta_raza = self.comunes.get("razas", {}).get("etiquetas") or {}
        self.relaciones = {}

    def rotulo_anio(self, anio):
        return "%d*" % anio if anio == self.anio_parcial else str(anio)

    def fila_de_vbp(self, categoria):
        """La FILA de JC a la que pertenece una categoria para calcular el VBP: la propia
        subcategoria, o el grupo entero si JC lo muestra en una sola fila (los bubalinos en
        la tabla de bovinos: "Bubalinos TOTAL 1.557 | $ 2.358 | $ 3.671,4"). El VBP de cada
        fila es sus tn x 1.000 x su precio promedio simple (E129 de "GanBov RAZ")."""
        grupo = self.grupo(categoria)
        return grupo if grupo in self.sin_detalle else categoria

    def pie(self, spec):
        return pr.pie_de_fuente(self.protocolo, sorted(self.faena.fuentes))

    def grupo(self, categoria):
        """'Bovino Novillo Regular ...' -> 'Novillo'; 'Bubalino Vaca' -> 'Bubalinos'."""
        partes = (categoria or "").split()
        if partes and partes[0] == "Bubalino":
            return "Bubalinos"
        return partes[1] if len(partes) > 1 else categoria

    def subcategoria(self, categoria):
        """La categoria sin el nombre de la especie ("Porcina Capón" -> "Capón")."""
        prefijo = self.comunes.get("prefijo_categoria") or "Bovino "
        texto = categoria.split(" ", 1)[1] if categoria.startswith(prefijo) else categoria
        return " ".join(texto.split())

    def raza(self, raza):
        return self.etiqueta_raza.get(raza, raza)


def _faena_total(ctx, anio, geo=None):
    """Toneladas y VBP del anio. El VBP es la suma de los de las FILAS de la tabla de JC (cada
    subcategoria, y los bubalinos como una sola), que es lo que suma su fila TOTALES."""
    datos = ctx.faena.por("categoria", anio, grupo_de=ctx.fila_de_vbp, geo=geo)
    return (sum(v["tn"] for v in datos.values()), sum(v["valor"] for v in datos.values()))


def indicadores_faena(ctx, spec, anio, geo=None):
    tn, valor = _faena_total(ctx, anio, geo)
    salida = []
    for decl in spec["indicadores"]:
        tipo = decl["indicador"]
        if tipo == "toneladas":
            salida.append(indicador(decl["etiqueta"], tn or None, "Tns", tipo, None, None,
                                    formato=lambda v: (pr.fmt_numero(v, 0), "")))
        elif tipo == "vbp":
            salida.append(indicador(decl["etiqueta"], valor / 1e6 if valor else None,
                                    "millones $", tipo, None, None,
                                    formato=lambda v: ("$ " + pr.fmt_numero(v, 0), "")))
        elif tipo == "cabezas":
            cab = sum(v["cabezas"] for v in ctx.faena.por("categoria", anio, geo=geo).values())
            salida.append(indicador(decl["etiqueta"], cab or None, "cab", tipo, None, None,
                                    formato=lambda v: (pr.fmt_numero(v, 0), "")))
        elif tipo == "peso_promedio":
            cab = sum(v["cabezas"] for v in ctx.faena.por("categoria", anio, geo=geo).values())
            salida.append(indicador(decl["etiqueta"], tn * 1000 / cab if cab else None, "kg",
                                    tipo, None, None,
                                    formato=lambda v: (pr.fmt_numero(v, 1), "")))
        elif tipo == "departamento_lider":
            # Ranking: provincial siempre (regla de JC), aunque haya un departamento elegido.
            # `medida` dice por que se mide el lider: tn (bovinos) o cabezas (porcinos).
            m = decl.get("medida", "tn")
            datos = ctx.faena.por("geo", anio)
            total = sum(v[m] for v in datos.values())
            geo_l, acum = sorted(datos.items(), key=lambda t: (-t[1][m], str(t[0])))[0]
            salida.append(indicador(
                decl["etiqueta"].replace("{departamento}", ctx.geo.nombre.get(geo_l, geo_l)),
                acum[m] / total if total else None, "", tipo, None, None,
                formato=lambda v, d=decl.get("decimales", 1): (pr.fmt_numero(v * 100, d), "%")))
        elif tipo == "raza_lider":
            m = decl.get("medida", "tn")
            datos = ctx.faena.por("raza", anio, geo=geo)
            excluir = set(decl.get("excluir") or [])
            candidatos = [(r, v[m]) for r, v in datos.items() if r not in excluir and v[m]]
            base = sum(v[m] for v in datos.values())
            if not candidatos or not base:
                salida.append(indicador(decl["etiqueta"].replace(" {raza}", ""), None, "",
                                        tipo, None, None))
                continue
            raza, valor_r = sorted(candidatos, key=lambda t: (-t[1], t[0]))[0]
            salida.append(indicador(decl["etiqueta"].replace("{raza}", ctx.raza(raza)),
                                    valor_r / base, "", tipo, None, None,
                                    formato=lambda v, d=decl.get("decimales", 1):
                                    (pr.fmt_numero(v * 100, d), "%")))
    return salida


def panel_faena_mapa(ctx, spec, anio, pie):
    declarado = spec["paneles"]["mapa"]
    datos = ctx.faena.por("geo", anio)
    deptos, con_dato = [], []
    for geo in ctx.geo.deptos:
        valor = (datos.get(geo) or {}).get("tn") or None
        deptos.append({"id": geo, "nombre": ctx.geo.nombre[geo], "v": valor})
        if valor is not None:
            con_dato.append(valor)
    if not con_dato:
        return panel_vacio(declarado["titulo"], "No hay ventas a faena en el año elegido.")
    escala = pr.quintiles(con_dato)
    rampa = ctx.colores.rampa("toneladas")
    for fila in deptos:
        fila["color"] = (ctx.colores.sin_dato if fila["v"] is None else
                         rampa[min(pr.clase_de(fila["v"], escala["cortes"]), len(rampa)) - 1])
        fila["t"] = (pr.fmt_numero(fila["v"], 0) + " tn") if fila["v"] is not None else "S/D"
    return {
        "titulo": declarado["titulo"],
        "subtitulo": pr.subtitulo_por_unidad(ctx.protocolo, "tn"),
        "pie": pie, "geojson": GEOJSON,
        "accion": declarado.get("rotulo_accion"),
        "accion_con_departamento": (declarado.get("seleccion_departamento") or {}).get(
            "rotulo_cambiar"),
        "selecciona": declarado.get("click_departamento") == EN_LA_MISMA_VISTA,
        "ficha": None,
        "rotulos": bool(declarado.get("rotulos_departamento")),
        "aspecto": aspecto_mapa(), "relacion": relacion_mapa(),
        "deptos": deptos, "unidad": "tn",
        "escala": escala_del_panel_mapa(ctx, deptos, escala, rampa, "tn"),
        "total": "Total provincial: %s tn" % pr.fmt_numero(sum(con_dato), 0),
    }


def panel_faena_categorias(ctx, spec, anio, pie, geo=None):
    """Categorias y subcategorias vendidas para faena: tn, % del grupo, $/kg, VBP, % del VBP."""
    declarado = spec["paneles"]["tabla-categorias"]
    datos = ctx.faena.por("categoria", anio, geo=geo)
    titulo = _con_departamento_faena(ctx, titulo_literal(declarado["titulo"],
                                                         anio=ctx.rotulo_anio(anio)), geo)
    if not datos:
        return panel_vacio(titulo, "No hay ventas a faena en la selección.")
    columnas = [{"etiqueta": e, "num": i > 0} for i, e in enumerate(declarado["encabezados"])]
    pct = lambda v, t: pr.fmt_pct(v / t * 100, 2) if t else "S/D"
    # El grupo que JC muestra en UNA fila (bubalinos) lleva SU precio promedio simple, el de
    # todas sus lineas juntas, y su VBP es tn x ese precio: "$ 2.358 | $ 3.671,4 | 100,00%".
    por_fila = ctx.faena.por("categoria", anio, grupo_de=ctx.fila_de_vbp, geo=geo)
    filas = []
    tn_total = vbp_total = 0.0
    for grupo in ctx.orden_grupos:
        subs = sorted(c for c in datos if ctx.grupo(c) == grupo and datos[c]["tn"])
        if not subs:
            continue
        tn_g = sum(datos[c]["tn"] for c in subs)
        if grupo in ctx.sin_detalle:
            acum = por_fila.get(grupo)
            precio = ctx.faena.precio_de(acum)
            vbp_g = acum["valor"] if acum else 0.0
            tn_total, vbp_total = tn_total + tn_g, vbp_total + vbp_g
            filas.append({"celdas": ["%s TOTAL" % ctx.etiqueta_grupo[grupo],
                                     pr.fmt_numero(tn_g, 0), "",
                                     "$ " + pr.fmt_numero(precio, 0) if precio else "S/D",
                                     "$ " + pr.fmt_numero(vbp_g / 1e6, 1), "100,00%"],
                          "actual": True, "inicia_grupo": True})
            continue
        vbp_g = sum(datos[c]["valor"] for c in subs)
        tn_total, vbp_total = tn_total + tn_g, vbp_total + vbp_g
        filas.append({"celdas": ["%s TOTAL" % ctx.etiqueta_grupo[grupo],
                                 pr.fmt_numero(tn_g, 0), "", "", "", ""],
                      "actual": True, "inicia_grupo": True})
        for c in subs:
            acum = datos[c]
            precio = ctx.faena.precio_de(acum)
            filas.append({"celdas": [ctx.subcategoria(c), pr.fmt_numero(acum["tn"], 0),
                                     pct(acum["tn"], tn_g),
                                     "$ " + pr.fmt_numero(precio, 0) if precio else "S/D",
                                     "$ " + pr.fmt_numero(acum["valor"] / 1e6, 1),
                                     pct(acum["valor"], vbp_g)]})
    # La fila TOTALES de JC no lleva precio: un promedio de precios de categorias distintas
    # no es el precio de nada.
    filas.append({"celdas": [declarado["rotulo_total"], pr.fmt_numero(tn_total, 0), "", "",
                             "$ " + pr.fmt_numero(vbp_total / 1e6, 1), ""],
                  "actual": True, "inicia_grupo": True})
    return {"titulo": titulo, "subtitulo": declarado["subtitulo"], "pie": pie,
            "nota": limpiar(declarado.get("nota") or ""), "columnas": columnas, "filas": filas}


def _con_departamento_faena(ctx, titulo, geo):
    return "%s - Dto %s" % (titulo, ctx.geo.nombre[geo]) if geo else titulo


def panel_faena_razas(ctx, spec, anio, pie, geo=None, declarado=None):
    """Toneladas por raza, de mayor a menor. `excluir` saca del cuadro lo que JC no pone en
    su tabla de razas (los bubalinos, que en la base 89 vienen como una "raza" mas: JC los
    muestra en la tabla de categorias y no aca)."""
    declarado = declarado or spec["paneles"]["tabla-razas"]
    excluir = set(declarado.get("excluir") or [])
    datos = {r: v for r, v in ctx.faena.por("raza", anio, geo=geo).items() if r not in excluir}
    titulo = _con_departamento_faena(ctx, titulo_literal(declarado["titulo"],
                                                         anio=ctx.rotulo_anio(anio)), geo)
    total = sum(v["tn"] for v in datos.values())
    if not total:
        return panel_vacio(titulo, "No hay ventas a faena en la selección.")
    filas = [{"celdas": [(declarado.get("etiquetas") or {}).get(r, ctx.raza(r)),
                         pr.fmt_numero(v["tn"], 0), pr.fmt_pct(v["tn"] / total * 100, 1)]}
             for r, v in sorted(datos.items(), key=lambda t: (-t[1]["tn"], str(t[0])))
             if v["tn"]]
    filas.append({"celdas": ["Total", pr.fmt_numero(total, 0), "100,0%"], "actual": True})
    return {"titulo": titulo, "subtitulo": pr.subtitulo_por_unidad(ctx.protocolo, "tn"),
            "pie": pie, "nota": limpiar(declarado.get("nota") or ""),
            "columnas": [{"etiqueta": "Raza", "num": False}, {"etiqueta": "Tn", "num": True},
                         {"etiqueta": "%/tot", "num": True}],
            "filas": filas}


def panel_faena_razas_y_departamentos(ctx, spec, anio, pie, geo=None):
    """UN cuadro con dos tablas lado a lado bajo un solo titulo, como en "GanBov RAZ": "Sgo.
    del Estero - Distribución de las tn enviadas a faena por raza y departamento de origen. %
    del total y peso promedio". A la izquierda las razas (con su nota XD / XZ) y a la derecha
    los departamentos. Con un departamento elegido cambian las razas; la de departamentos
    sigue provincial y remarca su fila."""
    declarado = spec["paneles"]["tabla-razas-departamentos"]
    razas = panel_faena_razas(ctx, spec, anio, pie, geo, declarado=declarado)
    deptos = panel_faena_departamentos(ctx, spec, anio, pie, declarado=declarado)
    titulo = titulo_literal(declarado["titulo"], anio=ctx.rotulo_anio(anio))
    if razas.get("vacio") and deptos.get("vacio"):
        return panel_vacio(titulo, "No hay ventas a faena en la selección.")
    bloques = [{"columnas": t["columnas"], "filas": t["filas"]}
               for t in (razas, deptos) if not t.get("vacio")]
    return {"titulo": _con_departamento_faena(ctx, titulo, geo) if geo else titulo,
            "subtitulo": "En toneladas, porcentaje del total y kilos por cabeza",
            "pie": pie, "nota": limpiar(declarado.get("nota") or ""), "bloques": bloques}


def panel_faena_departamentos(ctx, spec, anio, pie, declarado=None):
    declarado = declarado or spec["paneles"]["tabla-departamentos"]
    datos = ctx.faena.por("geo", anio)
    total = sum(v["tn"] for v in datos.values())
    cabezas = sum(v["cabezas"] for v in datos.values())
    titulo = titulo_literal(declarado["titulo"], anio=ctx.rotulo_anio(anio))
    if not total:
        return panel_vacio(titulo, "No hay ventas a faena en el año elegido.")
    filas = []
    for geo in sorted((g for g in datos if datos[g]["tn"]),
                      key=lambda g: pr.clave_alfabetica(ctx.geo.nombre.get(g, str(g)))):
        v = datos[geo]
        filas.append({"geo": geo, "celdas": [
            ctx.geo.nombre.get(geo, str(geo)), pr.fmt_numero(v["tn"], 0),
            pr.fmt_pct(v["tn"] / total * 100, 1),
            pr.fmt_numero(v["tn"] * 1000 / v["cabezas"], 1) if v["cabezas"] else "S/D"]})
    filas.append({"celdas": ["Total / Promedio", pr.fmt_numero(total, 0), "100,0%",
                             pr.fmt_numero(total * 1000 / cabezas, 1) if cabezas else "S/D"],
                  "actual": True})
    return {"titulo": titulo, "subtitulo": "En toneladas y kilos por cabeza", "pie": pie,
            "columnas": [{"etiqueta": "Departamento", "num": False},
                         {"etiqueta": "Tn", "num": True}, {"etiqueta": "%/tot", "num": True},
                         {"etiqueta": "Peso prom. por cabeza (kg)", "num": True}],
            "filas": filas}


def _anillo_tn(ctx, titulo, partes, pie, subtitulo):
    total = sum(v for _, v in partes)
    colores = ctx.colores.por_categoria([n for n, _ in partes], respetar_orden=True)
    centro, prefijo = pr.fmt_compacto(total)
    return {"titulo": titulo, "subtitulo": subtitulo, "pie": pie,
            "centro": centro, "centro_unidad": (prefijo + " tn").strip(), "centro_nota": "total",
            "porciones": [{"n": n, "v": v, "t": pr.fmt_numero(v, 0) + " tn",
                           "pct": pr.fmt_pct(v / total * 100, 1) if total else "S/D",
                           "color": colores[n]} for n, v in partes]}


def panel_faena_anillo(ctx, spec, anio, pie, id_panel, geo=None):
    declarado = spec["paneles"][id_panel]
    titulo = _con_departamento_faena(ctx, titulo_literal(declarado["titulo"],
                                                         anio=ctx.rotulo_anio(anio)), geo)
    if id_panel == "anillo-categorias":
        datos = ctx.faena.por("categoria", anio, grupo_de=ctx.grupo, geo=geo)
        partes = [(ctx.etiqueta_grupo.get(g, g).split(" (")[0], datos[g]["tn"])
                  for g in ctx.orden_grupos if g in datos and datos[g]["tn"]]
    elif id_panel == "anillo-razas":
        datos = ctx.faena.por("raza", anio, geo=geo)
        partes, _total = _top_y_resto([(ctx.raza(r), v["tn"]) for r, v in datos.items()],
                                      int(declarado.get("cuantos", 5)))
    else:
        datos = ctx.faena.por("geo", anio)
        partes, _total = _top_y_resto([(ctx.geo.nombre.get(g, str(g)), v["tn"])
                                       for g, v in datos.items()],
                                      int(declarado.get("cuantos", 5)))
    if not partes:
        return panel_vacio(titulo, "No hay ventas a faena en la selección.")
    return _anillo_tn(ctx, titulo, partes, pie, pr.subtitulo_por_unidad(ctx.protocolo, "tn"))


def panel_faena_precios(ctx, spec, id_panel, pie):
    """Precio mensual declarado en la venta a faena, una linea por raza."""
    declarado = spec["paneles"][id_panel]
    desde = int(declarado["desde"])
    meses = [(a, m) for a, m in ctx.faena.meses if a >= desde and m]
    # El nombre de cada serie: el de JC en ESTE grafico (`etiquetas`: "Yorkshire" en la
    # leyenda de "GanPorcRAZ") o el de la raza.
    nombre = lambda r: (declarado.get("etiquetas") or {}).get(r, ctx.raza(r))
    colores = ctx.colores.por_categoria([nombre(r) for r in declarado["razas"]],
                                        respetar_orden=True)
    series, todos = [], []
    for raza in declarado["razas"]:
        puntos = [ctx.faena.precio_de(ctx.faena.por("raza", a, m).get(raza)) for a, m in meses]
        todos.extend(v for v in puntos if v is not None)
        series.append({"nombre": nombre(raza), "color": colores[nombre(raza)],
                       "apilado": False, "puntos": puntos,
                       "textos": [("$ %s por kilo" % pr.fmt_numero(v, 0)) if v is not None
                                  else "S/D" for v in puntos]})
    if not todos:
        return panel_vacio(declarado["titulo"], "No hay precios declarados para estas razas.")
    marcas = pr.marcas_eje(0.0, max(todos))
    return {
        "titulo": declarado["titulo"],
        "subtitulo": pr.subtitulo_por_unidad(ctx.protocolo, "$/kg"),
        "pie": pie,
        "x": ["%s-%s" % (MESES_CORTOS[m - 1], str(a)[2:]) for a, m in meses],
        "etiquetas": ["%s %d" % (MESES_CORTOS[m - 1], a) for a, m in meses],
        "series": series,
        "eje": {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
                "etiquetas": {clave_js(x): pr.fmt_numero(x, 0) for x in marcas["marcas"]},
                "nombre": "$/kg"},
    }


def _orden_de_jc(declarado, clave, nombre):
    """El orden de las filas de una tabla de JC: el que declara el spec (`orden`, con las
    claves de la base) y, lo que no figure, despues y alfabetico."""
    orden = declarado.get("orden") or []
    return ((orden.index(clave), "") if clave in orden
            else (len(orden), pr.clave_alfabetica(nombre)))


def _anios_recientes(ctx, cuantos):
    """Los ultimos N anios, del mas reciente al mas viejo: como los ordena JC en sus tablas."""
    return list(reversed(ctx.anios))[:cuantos]


def panel_faena_por_anios(ctx, spec, id_panel, pie):
    """Una dimension (departamento o raza) con los anios LADO A LADO: el valor y su % del
    total de cada anio (hoja "GanPorcRAZ": "Cabezas totales y % enviadas a faena por
    departamento - años 2.024 a 2.026"). La medida es `cabezas` o `tn`."""
    declarado = spec["paneles"][id_panel]
    dimension, medida = declarado["dimension"], declarado["medida"]
    anios = _anios_recientes(ctx, int(declarado.get("anios", 3)))
    datos = {a: ctx.faena.por(dimension, a) for a in anios}
    totales = {a: sum(v[medida] for v in datos[a].values()) for a in anios}
    nombre = ((lambda g: ctx.geo.nombre.get(g, str(g))) if dimension == "geo" else ctx.raza)
    claves = sorted({k for a in anios for k, v in datos[a].items() if v[medida]},
                    key=lambda k: _orden_de_jc(declarado, k, nombre(k)))
    unidad = "Cabezas" if medida == "cabezas" else "Tn"
    columnas = [{"etiqueta": declarado["encabezado"], "num": False}]
    for a in anios:
        columnas += [{"etiqueta": "%s %s" % (ctx.rotulo_anio(a), unidad), "num": True},
                     {"etiqueta": "%s %%/tot" % ctx.rotulo_anio(a), "num": True}]

    def celdas(rotulo, valores):
        salida = [rotulo]
        for a in anios:
            v = valores(a)
            salida += [pr.fmt_numero(v, 0),
                       pr.fmt_pct(v / totales[a] * 100, 2) if totales[a] else "S/D"]
        return salida

    filas = [{"geo": k if dimension == "geo" else None,
              "celdas": celdas(nombre(k), lambda a, k=k: (datos[a].get(k) or {}).get(medida, 0.0))}
             for k in claves]
    filas.append({"celdas": celdas("TOTAL", lambda a: totales[a]), "actual": True})
    return {"titulo": titulo_literal(declarado["titulo"], desde=str(anios[-1]),
                                     hasta=ctx.rotulo_anio(anios[0])),
            "subtitulo": "En cabezas y porcentaje del total" if medida == "cabezas"
                         else "En toneladas y porcentaje del total",
            "pie": pie, "nota": limpiar(declarado.get("nota") or ""),
            "columnas": columnas, "filas": filas}


def panel_faena_peso_razas(ctx, spec, pie):
    """Peso promedio por cabeza (kg) de cada raza, un anio por columna, y el promedio."""
    declarado = spec["paneles"]["tabla-peso-razas"]
    anios = _anios_recientes(ctx, int(declarado.get("anios", 3)))
    datos = {a: ctx.faena.por("raza", a) for a in anios}
    excluir = set(declarado.get("excluir") or [])
    claves = sorted({k for a in anios for k, v in datos[a].items()
                     if v["cabezas"] and k not in excluir},
                    key=lambda k: _orden_de_jc(declarado, k, ctx.raza(k)))
    peso = lambda acum: (acum["tn"] * 1000 / acum["cabezas"]) if acum and acum["cabezas"] else None

    def celda(v):
        return pr.fmt_numero(v, 1) if v is not None else ""

    filas = [{"celdas": [ctx.raza(k)] + [celda(peso(datos[a].get(k))) for a in anios]}
             for k in claves]
    todos = {a: {"tn": sum(v["tn"] for v in datos[a].values()),
                 "cabezas": sum(v["cabezas"] for v in datos[a].values())} for a in anios}
    filas.append({"celdas": ["Promedio"] + [celda(peso(todos[a])) for a in anios],
                  "actual": True})
    return {"titulo": titulo_literal(declarado["titulo"], desde=str(anios[-1]),
                                     hasta=ctx.rotulo_anio(anios[0])),
            "subtitulo": "En kilos por cabeza", "pie": pie,
            "nota": limpiar(declarado.get("nota") or ""),
            "columnas": [{"etiqueta": "Raza", "num": False}]
                        + [{"etiqueta": ctx.rotulo_anio(a), "num": True} for a in anios],
            "filas": filas}


def panel_faena_precios_categorias(ctx, spec, id_panel, pie):
    """Precio mensual de UNA raza por categoria ("Híbrida Materna - Capón y Cerda")."""
    declarado = spec["paneles"][id_panel]
    desde = int(declarado["desde"])
    meses = [(a, m) for a, m in ctx.faena.meses if a >= desde and m]
    raza = declarado["raza"]
    nombres = [ctx.subcategoria(c) for c in declarado["categorias"]]
    colores = ctx.colores.por_categoria(nombres, respetar_orden=True)
    series, todos = [], []
    for categoria, nombre in zip(declarado["categorias"], nombres):
        puntos = [ctx.faena.precio_de(ctx.faena.por("categoria", a, m, raza=raza).get(categoria))
                  for a, m in meses]
        todos.extend(v for v in puntos if v is not None)
        series.append({"nombre": nombre, "color": colores[nombre], "apilado": False,
                       "puntos": puntos,
                       "textos": [("$ %s por kilo" % pr.fmt_numero(v, 0)) if v is not None
                                  else "S/D" for v in puntos]})
    if not todos:
        return panel_vacio(declarado["titulo"], "No hay precios declarados.")
    marcas = pr.marcas_eje(0.0, max(todos))
    return {"titulo": declarado["titulo"],
            "subtitulo": pr.subtitulo_por_unidad(ctx.protocolo, "$/kg"), "pie": pie,
            "x": ["%s-%s" % (MESES_CORTOS[m - 1], str(a)[2:]) for a, m in meses],
            "etiquetas": ["%s %d" % (MESES_CORTOS[m - 1], a) for a, m in meses],
            "series": series,
            "eje": {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
                    "etiquetas": {clave_js(x): pr.fmt_numero(x, 0) for x in marcas["marcas"]},
                    "nombre": "$/kg"}}


PANELES_FAENA = {
    "mapa": lambda ctx, spec, anio, pie: panel_faena_mapa(ctx, spec, anio, pie),
    "tabla-razas-departamentos": lambda ctx, spec, anio, pie:
        panel_faena_razas_y_departamentos(ctx, spec, anio, pie),
    "tabla-categorias": lambda ctx, spec, anio, pie: panel_faena_categorias(ctx, spec, anio, pie),
    "tabla-razas": lambda ctx, spec, anio, pie: panel_faena_razas(ctx, spec, anio, pie),
    "tabla-departamentos": panel_faena_departamentos,
    "anillo-categorias": lambda ctx, spec, anio, pie: panel_faena_anillo(
        ctx, spec, anio, pie, "anillo-categorias"),
    "anillo-razas": lambda ctx, spec, anio, pie: panel_faena_anillo(
        ctx, spec, anio, pie, "anillo-razas"),
    "anillo-departamentos": lambda ctx, spec, anio, pie: panel_faena_anillo(
        ctx, spec, anio, pie, "anillo-departamentos"),
    "precios-razas-1": lambda ctx, spec, anio, pie: panel_faena_precios(
        ctx, spec, "precios-razas-1", pie),
    "precios-razas-2": lambda ctx, spec, anio, pie: panel_faena_precios(
        ctx, spec, "precios-razas-2", pie),
    "precios-categorias": lambda ctx, spec, anio, pie: panel_faena_precios_categorias(
        ctx, spec, "precios-categorias", pie),
    "tabla-anios-deptos-cab": lambda ctx, spec, anio, pie: panel_faena_por_anios(
        ctx, spec, "tabla-anios-deptos-cab", pie),
    "tabla-anios-deptos-tn": lambda ctx, spec, anio, pie: panel_faena_por_anios(
        ctx, spec, "tabla-anios-deptos-tn", pie),
    "tabla-anios-razas-cab": lambda ctx, spec, anio, pie: panel_faena_por_anios(
        ctx, spec, "tabla-anios-razas-cab", pie),
    "tabla-anios-razas-tn": lambda ctx, spec, anio, pie: panel_faena_por_anios(
        ctx, spec, "tabla-anios-razas-tn", pie),
    "tabla-peso-razas": lambda ctx, spec, anio, pie: panel_faena_peso_razas(ctx, spec, pie),
}


def construir_tablero_faena(ctx, spec):
    # `solo_anio_defecto` (filtro del spec): la pagina es la foto del ultimo anio cerrado y no
    # se elige otro. JC, "GanBov RAZ" E141: "NO COLOCAREMOS POSIBILIDAD DE FILTRAR NADA".
    decl_anio = next((f for f in spec.get("filtros") or [] if f.get("id") == "anio"), {})
    anios = [ctx.anio_defecto] if decl_anio.get("solo_anio_defecto") else ctx.anios
    filtro = {"id": "anio", "etiqueta": "Año", "zona": "periodo",
              "opciones": [{"v": str(a), "t": ctx.rotulo_anio(a), "corto": str(a)[2:]}
                           for a in anios],
              "defecto": str(ctx.anio_defecto)}
    tablero = tablero_base(ctx, spec, [filtro])
    pie = ctx.pie(spec)
    ids = [p["id"] for p in spec["paneles"]["orden"]]
    desconocidos = [i for i in ids if i not in PANELES_FAENA and not i.startswith("texto-")]
    if desconocidos:
        raise pr.ErrorDeProtocolo("El tablero %s pide paneles que faena no sabe armar: %s"
                                  % (spec["slug_vista"], desconocidos))
    # Los graficos de precios son la serie mensual entera: no dependen del anio.
    # Tambien las tablas con los anios lado a lado y la de peso promedio: son toda la serie.
    fijos = {i: PANELES_FAENA[i](ctx, spec, None, pie) for i in ids
             if i.startswith("precios-") or i.startswith("tabla-anios-")
             or i == "tabla-peso-razas"}
    fijos.update({i: panel_texto(spec, i) for i in ids if i.startswith("texto-")})
    for anio in anios:
        tablero["combos"][str(anio)] = {
            "kpis": indicadores_faena(ctx, spec, anio),
            "paneles": {i: fijos[i] if i in fijos else PANELES_FAENA[i](ctx, spec, anio, pie)
                        for i in ids},
        }
    if (spec["paneles"].get("mapa") or {}).get("click_departamento") == EN_LA_MISMA_VISTA:
        # Con un departamento: los KPIs de volumen, las categorias, las razas y sus anillos.
        # El mapa, la tabla y el anillo por departamento y los precios siguen provinciales.
        cambian = {"tabla-categorias": panel_faena_categorias, "tabla-razas": panel_faena_razas,
                   "tabla-razas-departamentos": panel_faena_razas_y_departamentos}
        capa = {}
        for geo in sorted(g for g in ctx.faena.por("geo") if g in ctx.geo.nombre):
            combos, claves = {}, []
            for anio in anios:
                paneles = {i: f(ctx, spec, anio, pie, geo) for i, f in cambian.items()
                           if i in ids}
                for i in ("anillo-categorias", "anillo-razas"):
                    if i in ids:
                        paneles[i] = panel_faena_anillo(ctx, spec, anio, pie, i, geo)
                combos[str(anio)] = {"kpis": indicadores_faena(ctx, spec, anio, geo),
                                     "paneles": paneles}
                if _faena_total(ctx, anio, geo)[0]:
                    claves.append(str(anio))
            capa[geo] = {"nombre": ctx.geo.nombre[geo], "combos": combos,
                         "claves": sorted(claves)}
        tablero["capa_departamental"] = capa
    return tablero


# ==========================================================================
# Ganaderia · Bovinos · FEED LOTS, HILTON Y TAMBOS: hoja "GanBov FLHT" de la maqueta
# ==========================================================================
# Tres regimenes del rodeo bovino, cada uno en su base de SENASA (151 engorde a corral, 154
# Cuota Hilton, 152 tambos), con la misma forma: departamento x categoria, total y UP. Son
# los mismos animales que la base 48 contados con otro recorte: no se suman entre si ni con
# el stock general. El mapa y el anillo cambian con el regimen elegido ("Cambia mapa por
# variable" y "Cuando cambia mapa por variable, cambia grafico", celdas E77 y E86); las tres
# tablas estan siempre. Contra JC dan exactas: 98.324 / 173.670 / 41.453 cabezas y 393 UP.


class _ContextoRegimen(ContextoStock):
    """El contexto de UN regimen: el de stock con sus propios hechos (para reusar los cuadros
    de stock tal cual) y los colores y el orden de categorias del tablero."""

    def __init__(self, padre, con, mart):
        self.protocolo, self.comunes, self.theme = padre.protocolo, padre.comunes, padre.theme
        self.navegacion, self.colores = padre.navegacion, padre.colores
        self.agregado = "Total"
        self.hechos = stk.StockEspecie(con, {"principal": mart})
        self.anios = self.hechos.anios
        self.anios_filtro = self.hechos.anios_depto
        self.anio_defecto = self.anios_filtro[-1]
        orden = padre.comunes["categorias"]["orden"]
        self.orden_tabla = {"serie": orden, "departamentos": orden, "estratos": orden}
        self.categorias = [c for c in orden if c in self.hechos.categorias]
        self.categorias_de = {"serie": self.hechos.categorias,
                              "departamentos": self.hechos.categorias_depto,
                              "estratos": []}
        self.color_categoria = self.colores.por_categoria(self.categorias, respetar_orden=True)
        self.relaciones = {}


class ContextoRegimenes(ContextoStock):
    def __init__(self, con, familia):
        self.protocolo = pr.cargar_protocolo()
        self.comunes = pr.cargar_comunes(familia)
        self.theme = pr.cargar_theme()
        self.navegacion = pr.cargar_yaml(os.path.join(DIR_SITE, "navegacion.yaml"))
        self.colores = pr.Colores(self.protocolo, self.comunes, self.theme)
        self.agregado = "Total"
        self.regimenes = self.comunes["regimenes"]
        self.de = {r["id"]: _ContextoRegimen(self, con, r["mart"]) for r in self.regimenes}
        primero = self.de[self.regimenes[0]["id"]]
        self.hechos = primero.hechos
        self.anios, self.anio_defecto = primero.anios, primero.anio_defecto
        self.fuentes = set().union(*(c.hechos.fuentes for c in self.de.values()))
        self.relaciones = {}

    def pie(self, spec):
        return pr.pie_de_fuente(self.protocolo, sorted(self.fuentes))


def construir_tablero_regimenes(ctx, spec):
    filtro = {"id": "regimen", "etiqueta": "Régimen", "zona": "panel", "panel": "mapa",
              "opciones": [{"v": r["id"], "t": r["nombre"], "corto": r["etiqueta"]}
                           for r in ctx.regimenes],
              "defecto": ctx.regimenes[0]["id"]}
    tablero = tablero_base(ctx, spec, [filtro])
    pie = ctx.pie(spec)
    ids = [p["id"] for p in spec["paneles"]["orden"]]

    # La banda de KPIs no cambia con el regimen: es la de JC, el stock de cada uno y las UP
    # de los tres juntos (son establecimientos distintos: ahi la suma si tiene sentido).
    kpis = []
    for decl in spec["indicadores"]:
        sub = ctx.de[decl["regimen"]] if decl.get("regimen") else None
        if decl["medida"] == "unidades_productivas" and not sub:
            valor = sum(c.hechos.total_anual(c.anio_defecto, ctx.agregado, "unidades_productivas")
                        or 0.0 for c in ctx.de.values())
            unidad = "UP"
        else:
            valor = sub.hechos.total_anual(sub.anio_defecto, ctx.agregado, decl["medida"])
            unidad = "cab"
        kpis.append(indicador(decl["etiqueta"], valor, unidad, decl["medida"], None, None,
                              formato=lambda v: (pr.fmt_numero(v, 0), "")))

    # Las tres tablas: una por regimen, siempre a la vista. Cada una usa los cuadros de stock
    # con su propio contexto (`tabla-<regimen>` en el spec).
    tablas = {}
    for r in ctx.regimenes:
        id_tabla = "tabla-" + r["id"]
        if id_tabla in ids:
            sub = ctx.de[r["id"]]
            spec_tabla = dict(spec, paneles=dict(spec["paneles"],
                                                 **{"tabla-departamentos":
                                                    spec["paneles"][id_tabla]}))
            tablas[id_tabla] = panel_stock_tabla_departamentos(sub, spec_tabla,
                                                               sub.anio_defecto, pie)
    for r in ctx.regimenes:
        sub = ctx.de[r["id"]]
        spec_r = dict(spec, paneles=dict(spec["paneles"], **{
            "mapa": dict(spec["paneles"]["mapa"],
                         titulo=spec["paneles"]["mapa"]["titulo"].replace("{regimen}",
                                                                          r["nombre"])),
            "anillo-departamentos": dict(
                spec["paneles"]["anillo-departamentos"],
                titulo=spec["paneles"]["anillo-departamentos"]["titulo"].replace(
                    "{regimen}", r["etiqueta"]))}))
        paneles = dict(tablas)
        if "mapa" in ids:
            paneles["mapa"] = panel_mapa_stock(sub, spec_r, sub.anio_defecto, pie)
        if "anillo-departamentos" in ids:
            paneles["anillo-departamentos"] = panel_stock_anillo_departamentos(
                sub, spec_r, sub.anio_defecto, pie)
        tablero["combos"][r["id"]] = {"kpis": kpis, "paneles": paneles}
    return tablero


# ==========================================================================
# Ganaderia · APICOLA: hoja "GanApi" de la maqueta
# ==========================================================================
# Base 30 (RENAPA, MAGyP): apiarios y colmenas por departamento, una foto. JC: "SIN SELECCION
# DE DEPARTAMENTO, SOLO MOSTRANDO ESCALAS DE COLMENAS Y APIARIOS" (E66): el mapa tiene un
# selector colmenas / apiarios y no navega. Contra su hoja da exacto: 93.618 colmenas, 1.211
# apiarios, 77,3 colmenas por apiario, Rivadavia 102 apiarios y Choya 12.023 colmenas.


class ContextoApicola(ContextoStock):
    def __init__(self, con, familia):
        self.protocolo = pr.cargar_protocolo()
        self.comunes = pr.cargar_comunes(familia)
        self.theme = pr.cargar_theme()
        self.navegacion = pr.cargar_yaml(os.path.join(DIR_SITE, "navegacion.yaml"))
        self.colores = pr.Colores(self.protocolo, self.comunes, self.theme)
        self.geo = _Geo(con)
        self.hechos = self.geo
        ruta = os.path.join(DIR_MARTS, "%s.parquet" % self.comunes["mart"])
        tabla = "read_parquet('%s')" % ruta.replace("'", "''")
        self.valor, self.fuentes, anios = {}, set(), set()
        for anio, geo, medida, valor, fuente in con.execute(
                "SELECT anio, geo_id, medida, sum(valor), fuente FROM %s "
                "WHERE NOT es_agregado_geo AND valor IS NOT NULL GROUP BY ALL ORDER BY ALL"
                % tabla).fetchall():
            self.valor[(anio, geo, medida)] = valor
            self.fuentes.add(fuente)
            anios.add(anio)
        self.anio = max(anios)
        self.anios = [self.anio]
        self.anio_defecto = self.anio
        self.agregado = "Total"
        self.relaciones = {}

    def pie(self, spec):
        return pr.pie_de_fuente(self.protocolo, sorted(self.fuentes))

    def de(self, geo, medida):
        return self.valor.get((self.anio, geo, medida))

    def total(self, medida):
        valores = [v for (a, g, m), v in self.valor.items() if a == self.anio and m == medida]
        return sum(valores) if valores else None

    def deptos(self):
        return sorted({g for (a, g, m) in self.valor if a == self.anio},
                      key=lambda g: pr.clave_alfabetica(self.geo.nombre.get(g, str(g))))


def indicadores_apicola(ctx, spec):
    salida = []
    entero = lambda v: (pr.fmt_numero(v, 0), "")
    for decl in spec["indicadores"]:
        tipo = decl["indicador"]
        if tipo == "total":
            salida.append(indicador(decl["etiqueta"], ctx.total(decl["medida"]),
                                    decl.get("unidad", ""), tipo, None, None, formato=entero))
        elif tipo == "cociente":
            arriba, abajo = ctx.total(decl["numerador"]), ctx.total(decl["denominador"])
            salida.append(indicador(decl["etiqueta"], arriba / abajo if arriba and abajo else None,
                                    decl.get("unidad", ""), tipo, None, None,
                                    formato=lambda v: (pr.fmt_numero(v, 1), "")))
        elif tipo == "lider":
            medida = decl["medida"]
            geo, valor = sorted(((g, ctx.de(g, medida) or 0.0) for g in ctx.deptos()),
                                key=lambda t: (-t[1], pr.clave_alfabetica(
                                    ctx.geo.nombre.get(t[0], str(t[0])))))[0]
            salida.append(indicador(
                decl["etiqueta"].replace("{departamento}", ctx.geo.nombre.get(geo, str(geo))),
                valor, decl.get("unidad", ""), tipo, None, None, formato=entero))
    return salida


def panel_apicola_mapa(ctx, spec, medida, pie):
    declarado = spec["paneles"]["mapa"]
    deptos, con_dato = [], []
    for geo in ctx.geo.deptos:
        valor = ctx.de(geo, medida)
        deptos.append({"id": geo, "nombre": ctx.geo.nombre[geo], "v": valor})
        if valor is not None:
            con_dato.append(valor)
    escala = pr.quintiles(con_dato)
    rampa = ctx.colores.rampa(medida)
    unidad = declarado["unidades"][medida]
    for fila in deptos:
        fila["color"] = (ctx.colores.sin_dato if fila["v"] is None else
                         rampa[min(pr.clase_de(fila["v"], escala["cortes"]), len(rampa)) - 1])
        fila["t"] = ("%s %s" % (pr.fmt_numero(fila["v"], 0), unidad)
                     if fila["v"] is not None else "S/D")
    return {
        "titulo": declarado["titulo"].replace("{variable}", declarado["nombres"][medida]),
        "subtitulo": "En %s" % unidad, "pie": pie, "geojson": GEOJSON,
        "accion": None, "accion_con_departamento": None, "selecciona": False, "ficha": None,
        "rotulos": bool(declarado.get("rotulos_departamento")),
        "aspecto": aspecto_mapa(), "relacion": relacion_mapa(),
        "deptos": deptos, "unidad": unidad,
        "escala": escala_del_panel_mapa(ctx, deptos, escala, rampa, unidad),
        "total": "Total provincial: %s %s" % (pr.fmt_numero(ctx.total(medida), 0), unidad),
    }


def panel_apicola_tabla(ctx, spec, pie):
    """Apiarios, colmenas y % de las colmenas por departamento, alfabetico, con el total."""
    declarado = spec["paneles"]["tabla-departamentos"]
    total_c = ctx.total("colmenas")
    filas = [{"celdas": [ctx.geo.nombre.get(g, str(g)),
                         pr.fmt_numero(ctx.de(g, "apiarios"), 0),
                         pr.fmt_numero(ctx.de(g, "colmenas"), 0),
                         pr.fmt_pct((ctx.de(g, "colmenas") or 0.0) / total_c * 100, 2)]}
             for g in ctx.deptos()]
    filas.append({"celdas": [declarado["rotulo_total"], pr.fmt_numero(ctx.total("apiarios"), 0),
                             pr.fmt_numero(total_c, 0), "100,00%"], "actual": True})
    return {"titulo": titulo_literal(declarado["titulo"], anio=str(ctx.anio)),
            "subtitulo": "En apiarios, colmenas y porcentaje del total de colmenas", "pie": pie,
            "columnas": [{"etiqueta": "Departamento", "num": False},
                         {"etiqueta": "Apiarios", "num": True},
                         {"etiqueta": "Colmenas", "num": True}, {"etiqueta": "%", "num": True}],
            "filas": filas}


def panel_apicola_ranking(ctx, spec, pie):
    """Los departamentos de mas a menos colmenas, con su posicion (ranking, sin grafico)."""
    declarado = spec["paneles"]["tabla-ranking"]
    total_c = ctx.total("colmenas")
    ordenados = sorted(ctx.deptos(), key=lambda g: (-(ctx.de(g, "colmenas") or 0.0),
                                                    pr.clave_alfabetica(ctx.geo.nombre[g])))
    filas = [{"celdas": [ctx.geo.nombre.get(g, str(g)),
                         pr.fmt_numero(ctx.de(g, "colmenas"), 0),
                         pr.fmt_pct((ctx.de(g, "colmenas") or 0.0) / total_c * 100, 2),
                         "%dº" % (i + 1)]}
             for i, g in enumerate(ordenados)]
    filas.append({"celdas": [declarado["rotulo_total"], pr.fmt_numero(total_c, 0),
                             "100,00%", ""], "actual": True})
    return {"titulo": titulo_literal(declarado["titulo"], anio=str(ctx.anio)),
            "subtitulo": "En colmenas y porcentaje del total", "pie": pie,
            "columnas": [{"etiqueta": "Departamento", "num": False},
                         {"etiqueta": "Colmenas", "num": True}, {"etiqueta": "%", "num": True},
                         {"etiqueta": "Posición", "num": True}],
            "filas": filas}


def panel_apicola_anillo(ctx, spec, pie):
    declarado = spec["paneles"]["anillo-departamentos"]
    partes, total = _top_y_resto([(ctx.geo.nombre.get(g, str(g)), ctx.de(g, "colmenas"))
                                  for g in ctx.deptos()], int(declarado.get("cuantos", 5)))
    colores = ctx.colores.por_categoria([n for n, _ in partes], respetar_orden=True)
    centro, prefijo = pr.fmt_compacto(total)
    return {"titulo": titulo_literal(declarado["titulo"], anio=str(ctx.anio)),
            "subtitulo": "En colmenas", "pie": pie,
            "centro": centro, "centro_unidad": (prefijo + " colmenas").strip(),
            "centro_nota": "total provincial",
            "porciones": [{"n": n, "v": v, "t": pr.fmt_numero(v, 0) + " colmenas",
                           "pct": pr.fmt_pct(v / total * 100, 2), "color": colores[n]}
                          for n, v in partes]}


def construir_tablero_apicola(ctx, spec):
    medidas = spec["paneles"]["mapa"]["variables"]
    filtro = {"id": "variable", "etiqueta": "Variable", "zona": "panel", "panel": "mapa",
              "opciones": [{"v": m, "t": spec["paneles"]["mapa"]["nombres"][m]} for m in medidas],
              "defecto": medidas[0]}
    tablero = tablero_base(ctx, spec, [filtro])
    pie = ctx.pie(spec)
    kpis = indicadores_apicola(ctx, spec)
    fijos = {"tabla-departamentos": panel_apicola_tabla(ctx, spec, pie),
             "tabla-ranking": panel_apicola_ranking(ctx, spec, pie),
             "anillo-departamentos": panel_apicola_anillo(ctx, spec, pie)}
    ids = [p["id"] for p in spec["paneles"]["orden"]]
    for medida in medidas:
        paneles = {i: fijos[i] for i in ids if i in fijos}
        paneles["mapa"] = panel_apicola_mapa(ctx, spec, medida, pie)
        tablero["combos"][medida] = {"kpis": kpis, "paneles": paneles}
    return tablero


# ==========================================================================
# Capas del IGN (pedido de JC del 14-oct-2026, backlog 104)
# ==========================================================================
# Dos usos de las mismas capas, decididos por la usuaria el 14-oct-2026:
#   1. la seccion General > Infraestructura y riesgo (dos paginas: red vial y ferrocarril, y
#      amenazas hidrometeorologicas), con su propio contexto (`ContextoCapasIgn`);
#   2. CAPAS DE CONTEXTO que se prenden sobre los mapas que ya existen. Son opt-in por spec,
#      panel por panel (`paneles.mapa.capas: [rutas-nacionales, ...]`), y en un mapa de calor
#      arrancan SIEMPRE apagadas: con todo apagado el mapa es el de siempre, byte a byte en el
#      dibujo (ver `capas_del_panel`).
# Las capas viven en configs/dims/capas-ign/ (las bajo pipeline/capas_ign.py del WFS del IGN y
# se commitean ya recortadas). El build las COPIA a public/plataforma/geo/capas/: el sitio no
# le pide nada al servidor del IGN.
DIR_CAPAS_IGN = os.path.join(DIR_CONFIGS, "dims", "capas-ign")
# Los catalogos de capas de contexto, en orden. Cada uno declara su `carpeta` (bajo
# configs/dims/) y su `publicacion.capas`; los rotulos del control y de las citas salen del
# PRIMERO, que es el que los define para todos. Son CUATRO porque son cuatro organismos con
# cuatro procedencias distintas: las capas del IGN (red vial, ferrocarril, parajes), el tendido
# electrico del CFEE - Secretaria de Energia (que JC pidio el 15-nov-2026 junto a las viales),
# las seis capas tematicas del INTA (18-nov-2026) y el Ordenamiento Territorial de Bosques
# Nativos del Ministerio de Ambiente de la Nacion (30-nov-2026), que es el unico mapa de la
# lista de JC que el INTA tiene en su catalogo y NO publica en su servicio.
CATALOGOS_DE_CAPAS = ("capas-ign.yaml", "capas-energia.yaml", "capas-inta.yaml",
                      "capas-ambiente.yaml")

# Las geometrias que `capas.js` sabe dibujar sobre un `geo`. `poligonos` entro el 18-nov-2026
# con los mapas del INTA, que son de AREA: lo que dicen es el relleno de cada poligono (de que
# aptitud, de que zona es cada pedazo de la provincia), asi que dibujar solo el contorno seria
# perder el mapa. Son una serie `custom` y no `map`: la serie `map` dibuja el mapa REGISTRADO
# del geo (los departamentos), no un GeoJSON cualquiera.
GEOMETRIAS_DE_CAPA = ("lineas", "puntos", "poligonos")
RADIO_TIERRA_KM = 6371.0088          # radio medio (IUGG), el de la nota metodologica
FORMAS_CON_CAPAS = ("mapa", "mapa-capas")
_CATALOGO_CAPAS = None
# El valor del selector del mapa de amenazas que suma todos los eventos.
TOTAL_EVENTOS = "total"


def estilos_de_capa(id_capa, reglas, clave):
    """Las reglas de dibujo de una capa, listas para el navegador, validadas.

    El ultimo estilo tiene que ser el general (`cuando: {}`): si no, un rasgo que no coincida
    con ninguna regla quedaria sin dibujar. Vale igual para la leyenda de la provincia
    (`estilos`) y para la de "Mostrar todo el pais" (`estilos_pais`), que tiene mas clases
    porque fuera del limite aparecen clases que adentro no estan.
    """
    lista = []
    for e in reglas:
        item = {"cuando": {k: list(v) for k, v in (e.get("cuando") or {}).items()},
                "color": e["color"], "rotulo": e.get("rotulo", "")}
        for nombre in ("ancho", "trazo", "opacidad", "borde", "tamanio"):
            if nombre in e:
                item[nombre] = e[nombre]
        lista.append(item)
    if not lista or lista[-1]["cuando"]:
        raise pr.ErrorDeProtocolo(
            "El ultimo estilo de %s de la capa %s tiene que ser el general (`cuando: {}`): si "
            "no, un rasgo que no coincida con ninguno quedaria sin dibujar." % (clave, id_capa))
    return lista


def catalogo_capas():
    """Las capas que un mapa puede prender: {id: definicion lista para el navegador}.

    Junta dos fuentes, y ninguna se escribe aca: QUE es cada capa (archivo, etiqueta, tooltip,
    fuente) sale de los configs de CATALOGOS_DE_CAPAS (`publicacion`), y COMO se dibuja (color,
    ancho, trazo) de `colores.capas_de_contexto` del protocolo, porque es color de dato.
    """
    global _CATALOGO_CAPAS
    if _CATALOGO_CAPAS is not None:
        return _CATALOGO_CAPAS
    estilos = pr.cargar_protocolo()["colores"]["capas_de_contexto"]
    catalogo = {}
    rotulos = None
    for nombre_catalogo in CATALOGOS_DE_CAPAS:
        config = pr.cargar_yaml(os.path.join(DIR_CONFIGS, "dims", nombre_catalogo))
        publicacion = config["publicacion"]
        carpeta = os.path.join(DIR_CONFIGS, "dims", config["carpeta"])
        if rotulos is None:
            rotulos = {"rotulo_fuentes": publicacion["rotulo_fuentes"],
                       "rotulo_control": publicacion["rotulo_control"]}
        for id_capa, decl in publicacion["capas"].items():
            if id_capa in catalogo:
                raise pr.ErrorDeProtocolo(
                    "La capa %s esta declarada en dos catalogos (%s es el segundo): un id de "
                    "capa es unico en todo el sitio." % (id_capa, nombre_catalogo))
            origen = os.path.join(carpeta, decl["archivo"])
            if not os.path.exists(origen):
                raise pr.ErrorDeProtocolo("La capa %s pide %s, que no existe."
                                          % (id_capa, origen))
            if decl["geometria"] not in GEOMETRIAS_DE_CAPA:
                raise pr.ErrorDeProtocolo(
                    "La capa %s declara la geometria %r (%s)."
                    % (id_capa, decl["geometria"], ", ".join(GEOMETRIAS_DE_CAPA)))
            if id_capa not in estilos:
                raise pr.ErrorDeProtocolo(
                    "La capa %s no tiene estilo en _protocolo-presentacion.colores."
                    "capas_de_contexto: su color lo manda el protocolo, no el sitio." % id_capa)
            estilo = estilos[id_capa]
            lista = estilos_de_capa(id_capa, estilo["estilos"], "estilos")
            catalogo[id_capa] = {
                "origen": origen,
                "archivo": "%s/%s/%s" % (PREFIJO, publicacion["carpeta_publica"],
                                         decl["archivo"]),
                "etiqueta": decl["etiqueta"], "geometria": decl["geometria"],
                "tooltip": decl["tooltip"], "fuente": decl["fuente"],
                "grande": bool(decl.get("grande")), "halo": estilo.get("halo", 0),
                # `rotulos`: el nombre de cada punto se ESCRIBE al lado, no solo en el
                # mouseover (las ciudades y pueblos, JC 15-nov-2026). Solo para puntos.
                "rotulos": bool(decl.get("rotulos")),
                # `clases_al_prender`: la lista de clases de la capa se muestra SOLO cuando la
                # capa esta prendida. Lo piden las capas tematicas del INTA, que traen seis,
                # diez o doce clases con nombres largos: apagadas, su leyenda ocupaba mas que el
                # mapa y lo primero que se leia era la lista de clases de un mapa que no estaba
                # dibujado. Las capas del IGN no lo piden (traen dos variantes de una linea) y
                # siguen mostrandolas siempre, que es como JC aprobo Infraestructura.
                "clases_al_prender": bool(decl.get("clases_al_prender")),
                "estilos": lista,
            }
            # "Mostrar todo el pais": la version de la capa que el INTA sirve ENTERA, sin el
            # recorte contra el contorno de la provincia (pipeline/capas_pais.py). La declara
            # el catalogo con `archivo_pais`, y el navegador la baja solo cuando el visitante
            # aprieta el boton: son archivos que no hacen falta para la vista de siempre.
            #
            # Y VIENE CON SU PROPIA LEYENDA, que no es un adorno: fuera de la provincia
            # aparecen clases que adentro no existen (las cuencas pasan de 6 a 16 macrocuencas),
            # y una leyenda que no las nombrara dejaria colores en el mapa sin renglon que los
            # explique. Las dos listas salen del SLD del INTA, no de aca.
            if decl.get("archivo_pais"):
                origen_pais = os.path.join(carpeta, decl["archivo_pais"])
                if not os.path.exists(origen_pais):
                    raise pr.ErrorDeProtocolo("La capa %s pide %s, que no existe."
                                              % (id_capa, origen_pais))
                if "estilos_pais" not in estilo:
                    raise pr.ErrorDeProtocolo(
                        "La capa %s declara `archivo_pais` y no tiene `estilos_pais` en "
                        "_protocolo-presentacion.colores.capas_de_contexto: fuera de la "
                        "provincia hay clases que adentro no estan y sin su leyenda el mapa "
                        "mostraria colores sin explicar." % id_capa)
                catalogo[id_capa]["origen_pais"] = origen_pais
                catalogo[id_capa]["archivo_pais"] = "%s/%s/%s" % (
                    PREFIJO, publicacion["carpeta_publica"], decl["archivo_pais"])
                catalogo[id_capa]["estilos_pais"] = estilos_de_capa(
                    id_capa, estilo["estilos_pais"], "estilos_pais")
                # `parches_sueltos`: la capa son parches chicos y sueltos, no un tapiz. Decide
                # como se la dibuja con el pais a la vista, y es un dato de la capa, no un
                # gusto. El mapa saltea lo que mide menos de un pixel, porque no se ve y cuesta
                # igual que lo grande. En un tapiz (la cobertura del suelo) eso no se nota: lo
                # que se saca lo tapa el vecino. En una capa de parches sueltos se nota todo,
                # porque no hay vecino: las areas ganaderas deforestadas son 33.222 parches de
                # 1 a 100 ha, o sea 0,02 a 0,2 pixeles con el pais en 640, asi que al saltearlos
                # la capa desaparecia (medido el 25-nov-2026: 54 pixeles verdes contra 1.671).
                # Declarandola, esos parches se dibujan juntos como una marca de presencia del
                # tamanio del pixel. Ver `agruparEnCeldas` en cliente/capas.js.
                catalogo[id_capa]["parches_sueltos"] = bool(decl.get("parches_sueltos"))
            if decl.get("rotulos") and decl["geometria"] != "puntos":
                raise pr.ErrorDeProtocolo(
                    "La capa %s pide `rotulos` y es de %s: los rotulos solo se dibujan sobre "
                    "capas de puntos." % (id_capa, decl["geometria"]))
    _CATALOGO_CAPAS = dict(rotulos, capas=catalogo)
    return _CATALOGO_CAPAS


def capas_del_panel(tablero, id_panel, definicion):
    """Las capas que declara un panel, validadas, en el orden del spec: [{id, etiqueta,
    prendida}]. Lista vacia si el panel no declara ninguna (lo de siempre).

    Se acepta `capas: [id, ...]` (todas apagadas) o `capas: [{id, prendida}, ...]`. En un mapa
    de CALOR (forma `mapa`) ninguna puede arrancar prendida: JC ya valido esas maquetas y con
    todo apagado tienen que verse exactamente igual que antes. Un id que no este en el
    catalogo, o capas en un panel que no es un mapa, cortan la corrida.
    """
    declaradas = (definicion or {}).get("capas") or []
    if not declaradas:
        return []
    if id_panel not in FORMAS_CON_CAPAS:
        raise pr.ErrorDeProtocolo(
            "El panel %s del tablero %s declara `capas`, y solo un mapa (%s) sabe dibujarlas."
            % (id_panel, tablero["slug"], ", ".join(FORMAS_CON_CAPAS)))
    catalogo = catalogo_capas()["capas"]
    salida, vistas = [], set()
    for item in declaradas:
        item = item if isinstance(item, dict) else {"id": item}
        id_capa = item["id"]
        if id_capa not in catalogo:
            raise pr.ErrorDeProtocolo(
                "El panel %s del tablero %s pide la capa %r, que no esta en los catalogos de "
                "configs/dims/ (publicacion.capas). Disponibles: %s"
                % (id_panel, tablero["slug"], id_capa, ", ".join(sorted(catalogo))))
        if id_capa in vistas:
            raise pr.ErrorDeProtocolo("El panel %s del tablero %s repite la capa %s."
                                      % (id_panel, tablero["slug"], id_capa))
        vistas.add(id_capa)
        prendida = bool(item.get("prendida"))
        if prendida and id_panel == "mapa":
            raise pr.ErrorDeProtocolo(
                "El mapa de calor del tablero %s prende la capa %s al abrir. Sobre un mapa de "
                "calor las capas arrancan APAGADAS (decision de la usuaria del 14-oct-2026)."
                % (tablero["slug"], id_capa))
        if "solo" in item:
            solo_de_capa(tablero["slug"], id_panel, id_capa, item["solo"])
        salida.append({"id": id_capa, "etiqueta": catalogo[id_capa]["etiqueta"],
                       "prendida": prendida})
    return salida


# ------------------------------------------------------------------ `solo:` de una capa
# EL FILTRO `solo:` (JC, 27-nov-2026, backlog 142: del ferrocarril "dejar solo las OPERATIVAS
# actuales"). Es un filtro sobre las propiedades de cada rasgo, con la misma forma que el
# `cuando` de los estilos: `solo: {estado: [Activo]}` publica solo los rasgos cuyo `estado` es
# `Activo`. Se aplica EN EL BUILD: el archivo que se publica ya no trae lo filtrado, asi que lo
# que se saca no llega al navegador (no se baja para esconderlo ahi).
#
# Corta la corrida si el filtro deja la capa vacia, si nombra una propiedad que algun rasgo no
# trae, o si nombra un valor que la capa no tiene. "El dominio de la capa" se lee como los
# valores que la capa TIENE en su archivo, no los del catalogo del organismo: un valor que el
# IGN define pero que en la provincia no aparece ("En construcción") filtraria todo y es casi
# seguro un error de tipeo o un dato que cambio.
_RASGOS_DE_CAPA = {}


def rasgos_de_capa(ruta):
    """El GeoJSON de una capa tal cual esta en configs/dims/, leido una sola vez por corrida."""
    if ruta not in _RASGOS_DE_CAPA:
        with open(ruta, encoding="utf-8") as f:
            _RASGOS_DE_CAPA[ruta] = json.load(f)
    return _RASGOS_DE_CAPA[ruta]


def solo_de_capa(slug, id_panel, id_capa, solo):
    """El `solo:` de una capa, validado contra su archivo: {propiedad: [valores]}."""
    if not isinstance(solo, dict) or not solo:
        raise pr.ErrorDeProtocolo(
            "La capa %s del panel %s del tablero %s declara `solo: %r`: tiene que ser "
            "{propiedad: [valores]}, como el `cuando` de los estilos."
            % (id_capa, id_panel, slug, solo))
    capa = catalogo_capas()["capas"][id_capa]
    limpio = {}
    for propiedad in sorted(solo):
        valores = solo[propiedad]
        if not isinstance(valores, list) or not valores:
            raise pr.ErrorDeProtocolo(
                "La capa %s del tablero %s declara `solo.%s: %r`: tiene que ser una lista de "
                "valores." % (id_capa, slug, propiedad, valores))
        limpio[propiedad] = [str(v) for v in valores]
    for ruta in [capa["origen"]] + ([capa["origen_pais"]] if capa.get("origen_pais") else []):
        rasgos = rasgos_de_capa(ruta)["features"]
        for propiedad, valores in limpio.items():
            sin_propiedad = sum(1 for r in rasgos
                                if propiedad not in (r.get("properties") or {}))
            if sin_propiedad:
                raise pr.ErrorDeProtocolo(
                    "El `solo` de la capa %s (tablero %s) filtra por `%s`, y %d rasgos de %s no "
                    "traen esa propiedad." % (id_capa, slug, propiedad, sin_propiedad, ruta))
            dominio = sorted({str(r["properties"][propiedad]) for r in rasgos})
            fuera = [v for v in valores if v not in dominio]
            if fuera:
                raise pr.ErrorDeProtocolo(
                    "El `solo` de la capa %s (tablero %s) nombra %s en `%s`, que la capa no "
                    "tiene. Valores de la capa: %s"
                    % (id_capa, slug, fuera, propiedad, ", ".join(dominio)))
        if not filtrar_rasgos(rasgos, limpio):
            raise pr.ErrorDeProtocolo(
                "El `solo` de la capa %s (tablero %s) deja la capa vacia: ningun rasgo de %s "
                "cumple %s." % (id_capa, slug, ruta, limpio))
    return limpio


def filtrar_rasgos(rasgos, solo):
    """Los rasgos que cumplen TODAS las propiedades de `solo`, en el orden del archivo."""
    return [r for r in rasgos
            if all(str((r.get("properties") or {}).get(p)) in v for p, v in solo.items())]


def solo_del_tablero(tablero):
    """{id_capa: solo} de las capas que este tablero publica filtradas."""
    salida = {}
    for declarado in tablero["paneles"].get("orden") or []:
        definicion = tablero["paneles"].get(declarado["id"]) or {}
        for item in definicion.get("capas") or []:
            if isinstance(item, dict) and "solo" in item:
                salida[item["id"]] = solo_de_capa(tablero["slug"], declarado["id"], item["id"],
                                                  item["solo"])
    return salida


def geojson_filtrado(ruta, solo):
    """El GeoJSON de la capa con solo los rasgos que pide `solo`, escrito determinista."""
    geo = dict(rasgos_de_capa(ruta))
    geo["features"] = filtrar_rasgos(geo["features"], solo)
    return json_determinista(geo)


# ------------------------------------------------------- que capas se pueden ver juntas
# `compatibilidad_de_capas` de un mapa con capas (JC, 27-nov-2026, backlog 142: "no se deben
# poder marcar todas las variables juntas, solo las relacionadas"; doctrina-jc.md, seccion 11).
# El build la VALIDA y le manda al navegador lo justo para resolverla: las combinaciones en el
# orden declarado y el aviso con lo que ya se sabe escrito. Como se elige la combinacion al
# prender una capa incompatible esta en `resolverCompatibilidad` (cliente/capas.js).
REACCIONES_DE_COMPATIBILIDAD = ("apagar-las-otras",)
MARCAS_DEL_AVISO = ("capa", "apagadas", "companeras")
# Como se enumeran las capas en el aviso ("A, B y C"). Es texto de pantalla: lo escribe el
# build y el navegador solo lo usa para juntar las apagadas, que recien se saben al clic.
SEPARADORES_DE_LISTA = {"entre": ", ", "ultimo": " y "}


def enumerar(nombres):
    if len(nombres) <= 1:
        return "".join(nombres)
    return (SEPARADORES_DE_LISTA["entre"].join(nombres[:-1]) + SEPARADORES_DE_LISTA["ultimo"]
            + nombres[-1])


def compatibilidad_de_capas(spec, id_panel="mapa-capas"):
    """La regla de capas combinables del panel, validada, lista para el navegador; None si el
    panel no la declara (todas se combinan con todas, que es lo de siempre)."""
    definicion = spec["paneles"].get(id_panel) or {}
    regla = definicion.get("compatibilidad_de_capas")
    if not regla:
        return None
    slug = spec["id"]
    catalogo = catalogo_capas()["capas"]
    capas = [c if isinstance(c, dict) else {"id": c} for c in definicion.get("capas") or []]
    ids = [c["id"] for c in capas]
    referencia = list(regla.get("referencia") or [])
    combinaciones = regla.get("combinaciones") or []
    if not combinaciones:
        raise pr.ErrorDeProtocolo("`compatibilidad_de_capas` de %s no declara combinaciones."
                                  % slug)
    if regla.get("al_prender_incompatible") not in REACCIONES_DE_COMPATIBILIDAD:
        raise pr.ErrorDeProtocolo(
            "`compatibilidad_de_capas.al_prender_incompatible` de %s dice %r; se conoce: %s."
            % (slug, regla.get("al_prender_incompatible"),
               ", ".join(REACCIONES_DE_COMPATIBILIDAD)))
    nombradas = set(referencia)
    vistas_ids = set()
    salida_combinaciones = []
    for combinacion in combinaciones:
        cid = combinacion.get("id")
        miembros = list(combinacion.get("capas") or [])
        if not cid or cid in vistas_ids or len(miembros) < 1:
            raise pr.ErrorDeProtocolo(
                "Una combinacion de `compatibilidad_de_capas` de %s no tiene id, lo repite o no "
                "tiene capas (%r)." % (slug, combinacion))
        vistas_ids.add(cid)
        en_referencia = [m for m in miembros if m in referencia]
        if en_referencia:
            raise pr.ErrorDeProtocolo(
                "La combinacion %s de %s nombra %s, que es de referencia: las de referencia se "
                "combinan con todo y no van en ninguna combinacion." % (cid, slug, en_referencia))
        nombradas.update(miembros)
        salida_combinaciones.append({"id": cid, "capas": miembros})
    extra = sorted(nombradas - set(ids))
    if extra:
        raise pr.ErrorDeProtocolo(
            "`compatibilidad_de_capas` de %s nombra %s, que no estan en `capas` del panel."
            % (slug, extra))
    sueltas = [i for i in ids if i not in nombradas]
    if sueltas:
        raise pr.ErrorDeProtocolo(
            "Las capas %s de %s no estan en ninguna combinacion ni en `referencia`: no se sabria "
            "con que se pueden ver." % (sueltas, slug))
    iniciales = [c["id"] for c in capas if c.get("prendida") and c["id"] not in referencia]
    if not any(set(iniciales) <= set(c["capas"]) for c in salida_combinaciones):
        raise pr.ErrorDeProtocolo(
            "Las capas que %s prende al abrir (%s) no entran juntas en ninguna combinacion de "
            "`compatibilidad_de_capas`." % (slug, ", ".join(iniciales)))
    aviso = " ".join(str(regla.get("aviso") or "").split())
    if not aviso:
        raise pr.ErrorDeProtocolo("`compatibilidad_de_capas` de %s no tiene `aviso`." % slug)
    marcas = set(re.findall(r"\{(\w+)\}", aviso))
    raras = sorted(marcas - set(MARCAS_DEL_AVISO))
    if raras:
        raise pr.ErrorDeProtocolo("El `aviso` de %s usa %s; se conocen: %s."
                                  % (slug, raras, ", ".join(MARCAS_DEL_AVISO)))
    etiqueta = {i: catalogo[i]["etiqueta"] for i in ids}
    # El aviso de cada (capa que se prende, combinacion elegida), con {capa} y {companeras} ya
    # escritos. {apagadas} queda: depende de que habia prendido, que se sabe recien al clic.
    avisos = {}
    for combinacion in salida_combinaciones:
        for capa in combinacion["capas"]:
            companeras = [etiqueta[m] for m in combinacion["capas"] if m != capa]
            avisos.setdefault(capa, {})[combinacion["id"]] = (
                aviso.replace("{capa}", etiqueta[capa])
                     .replace("{companeras}", enumerar(companeras)))
    return {"referencia": referencia, "combinaciones": salida_combinaciones,
            "avisos": avisos, "etiquetas": etiqueta, "separadores": SEPARADORES_DE_LISTA}


# ------------------------------------------------------------- el pie de un mapa de capa
# `pie` y `cita_de_origen` de los mapas del INTA (JC, 27-nov-2026, backlog 143; doctrina-jc.md,
# seccion 12): el pie dice de donde se descargo la capa y, cuando este copiada, la cita del
# lugar de origen. Reemplaza a la cita que arma `pintarPie` con las capas prendidas.
ESTADOS_DE_CITA = ("pendiente", "completa")


def pie_de_mapa_de_capas(spec, con_pais):
    """{provincia, pais} con el texto del pie, o None si el panel no declara `pie`."""
    definicion = spec["paneles"].get("mapa-capas") or {}
    pie = definicion.get("pie")
    if not pie:
        return None
    slug = spec["id"]
    for clave in ("fuente", "descarga"):
        if not str(pie.get(clave) or "").strip():
            raise pr.ErrorDeProtocolo("El `pie` del mapa de %s no tiene `%s`." % (slug, clave))
    if con_pais != bool(pie.get("descarga_pais")):
        raise pr.ErrorDeProtocolo(
            "El `pie` del mapa de %s %s `descarga_pais` y el panel %s «Mostrar todo el país»: "
            "con el pais a la vista se dibuja otra descarga y el pie tiene que decir cual."
            % (slug, "declara" if pie.get("descarga_pais") else "no declara",
               "ofrece" if con_pais else "no ofrece"))
    cita = definicion.get("cita_de_origen") or {"estado": "pendiente"}
    if cita.get("estado") not in ESTADOS_DE_CITA:
        raise pr.ErrorDeProtocolo("`cita_de_origen.estado` de %s dice %r (%s)."
                                  % (slug, cita.get("estado"), ", ".join(ESTADOS_DE_CITA)))
    copiada = []
    if cita["estado"] == "completa":
        if not str(cita.get("texto_literal") or "").strip():
            raise pr.ErrorDeProtocolo(
                "`cita_de_origen` de %s esta `completa` y no tiene `texto_literal`: la cita se "
                "copia del lugar de origen, no se arma." % slug)
        # Tal cual: ni se reescribe ni se completa. Solo se juntan los renglones del YAML.
        copiada = [" ".join(str(cita[c]).split()) for c in ("autoria", "texto_literal")
                   if str(cita.get(c) or "").strip()]

    def texto(descarga):
        renglones = [" ".join(str(pie["fuente"]).split()), " ".join(str(descarga).split())]
        armado = " · ".join(renglones + copiada)
        # Mientras la cita esta pendiente, el pie no puede anunciarlo (doctrina-jc.md, sec. 12).
        if cita["estado"] == "pendiente" and "pendiente" in armado.lower():
            raise pr.ErrorDeProtocolo("El pie del mapa de %s dice 'pendiente': %r"
                                      % (slug, armado))
        return armado

    return {"provincia": texto(pie["descarga"]),
            "pais": texto(pie["descarga_pais"]) if con_pais else None}


def catalogo_del_tablero(tablero):
    """Lo que el navegador necesita para dibujar las capas que nombra ESTE tablero: viaja en
    su JSON de datos (`capas`), y solo si nombra alguna. Sin capas el payload no cambia."""
    ids = []
    for declarado in tablero["paneles"].get("orden") or []:
        for capa in capas_del_panel(tablero, declarado["id"],
                                    tablero["paneles"].get(declarado["id"])):
            if capa["id"] not in ids:
                ids.append(capa["id"])
    if not ids:
        return None
    catalogo = catalogo_capas()
    return {"rotulo_fuentes": catalogo["rotulo_fuentes"],
            "capas": {i: {k: v for k, v in catalogo["capas"][i].items()
                          if k not in ("origen", "origen_pais")}
                      for i in ids}}


def km_de_linea(geometria):
    """Largo de una LineString o MultiLineString en km: haversine entre puntos consecutivos.
    Determinista: recorre siempre en el orden del archivo."""
    import math
    partes = (geometria["coordinates"] if geometria["type"] == "MultiLineString"
              else [geometria["coordinates"]])
    total = 0.0
    for parte in partes:
        for (lon1, lat1), (lon2, lat2) in zip(parte, parte[1:]):
            p1, p2 = math.radians(lat1), math.radians(lat2)
            dp, dl = p2 - p1, math.radians(lon2 - lon1)
            h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
            total += 2 * RADIO_TIERRA_KM * math.asin(math.sqrt(h))
    return total


class ContextoCapasIgn:
    """El contexto de General > Infraestructura y riesgo. No lee marts: lee las capas del IGN
    de configs/dims/capas-ign/ y los nombres de los departamentos de dim_geo."""

    familia = "capas-ign"
    # La propiedad que abre cada capa de lineas en la tabla de km.
    # La propiedad que abre cada capa de lineas (el tendido electrico abre por NIVEL de
    # tension, 15-nov-2026). Vive en `capas_departamento` porque los km por departamento
    # (RF25) tienen que usar el MISMO corte que esta tabla provincial: con dos copias, un
    # corte nuevo en un lado dejaba los dos numeros sin poder compararse.
    APERTURA = cap_dep.APERTURA

    def __init__(self, con):
        self.protocolo = pr.cargar_protocolo()
        self.comunes = pr.cargar_comunes(self.familia)
        self.theme = pr.cargar_theme()
        self.navegacion = pr.cargar_yaml(os.path.join(DIR_SITE, "navegacion.yaml"))
        self.colores = pr.Colores(self.protocolo, self.comunes, self.theme)
        self.geo = _Geo(con)
        self.hechos = self.geo
        self.notas = self.comunes["notas_metodologicas"]
        catalogo = catalogo_capas()["capas"]
        # Km por capa y por valor de su apertura: {(capa, valor): km}.
        self.km = {}
        for capa, propiedad in sorted(self.APERTURA.items()):
            with open(catalogo[capa]["origen"], encoding="utf-8") as f:
                for feature in json.load(f)["features"]:
                    clave = (capa, feature["properties"][propiedad])
                    self.km[clave] = self.km.get(clave, 0.0) + km_de_linea(feature["geometry"])
        with open(catalogo["estaciones-ferrocarril"]["origen"], encoding="utf-8") as f:
            self.estaciones = [x["properties"] for x in json.load(f)["features"]]
        with open(os.path.join(DIR_CAPAS_IGN, "amenazas-desinventar.json"), encoding="utf-8") as f:
            self.desinventar = json.load(f)
        with open(os.path.join(DIR_CAPAS_IGN, "amenazas-sinagir.json"), encoding="utf-8") as f:
            self.sinagir = json.load(f)
        # Los departamentos de DESINVENTAR tienen que ser los de dim_geo: si el IGN cambia un
        # codigo, se corta aca y no sale un mapa con un departamento en blanco.
        self.registros = {}
        for fila in self.desinventar["departamentos"]:
            if fila["geo_id"] not in self.geo.nombre:
                raise pr.ErrorDeProtocolo("DESINVENTAR trae el departamento %s, que no esta en "
                                          "dim_geo." % fila["geo_id"])
            self.registros[fila["geo_id"]] = fila
        faltan = [g for g in self.geo.deptos if g not in self.registros]
        if faltan:
            raise pr.ErrorDeProtocolo("DESINVENTAR no trae los departamentos %s." % faltan)
        # Los eventos con algun registro en la provincia, de mas a menos frecuente (empate:
        # el orden del IGN). Los que no tienen ninguno no entran al selector ni a la tabla.
        orden_ign = self.desinventar["eventos"]
        totales = {e: sum(f["eventos"][e] for f in self.registros.values()) for e in orden_ign}
        self.total_evento = totales
        self.eventos = sorted([e for e in orden_ign if totales[e] > 0],
                              key=lambda e: (-totales[e], orden_ign.index(e)))
        self.anio = None

    def notas_de(self, spec, extra=()):
        ids = list(spec.get("notas_metodologicas") or []) + list(extra)
        return [{"titulo": self.notas[i]["titulo"], "texto": " ".join(self.notas[i]["texto"].split())}
                for i in ids if i in self.notas]

    def fuente(self, clave):
        return self.comunes["fuentes"][clave]

    def km_de(self, capa, valor=None):
        return sum(v for (c, x), v in self.km.items() if c == capa and (valor is None or x == valor))

    def registros_de(self, geo, evento):
        fila = self.registros[geo]
        return fila["registros"] if evento == TOTAL_EVENTOS else fila["eventos"][evento]

    def total_registros(self, evento=TOTAL_EVENTOS):
        return sum(self.registros_de(g, evento) for g in self.geo.deptos)

    def nombre(self, geo):
        return self.geo.nombre.get(geo, str(geo))



def _km(valor):
    """Km enteros con punto de miles; el cero se escribe con guion (convencion de JC)."""
    return "–" if not valor or round(valor) == 0 else pr.fmt_numero(valor, 0)


def indicadores_red_vial(ctx, spec):
    entero = lambda v: (pr.fmt_numero(v, 0), "")
    salida = []
    for decl in spec["indicadores"]:
        if decl["indicador"] == "km":
            kpi = indicador(decl["etiqueta"], ctx.km_de(decl["capa"], decl.get("estado")),
                            "km", "km", None, None, formato=entero)
        elif decl["indicador"] == "estaciones":
            activas = sum(1 for e in ctx.estaciones if e["estado"] == "Activo")
            kpi = indicador(decl["etiqueta"], len(ctx.estaciones), "", "estaciones", None, None,
                            formato=entero)
            if decl.get("nota"):
                kpi["nota"] = decl["nota"].replace("{activas}", pr.fmt_numero(activas, 0))
        else:
            raise pr.ErrorDeProtocolo("Indicador %r desconocido en %s"
                                      % (decl["indicador"], spec["id"]))
        salida.append(kpi)
    return salida


def valores_por_departamento(ctx, spec):
    """{capa: {etiqueta, deptos: {geo_id: texto}}} para la consulta departamental (RF25).

    Sale de `configs/dims/capas-por-departamento.csv`, que se calcula una vez con
    `python -m pipeline.capas_departamento` y se commitea. Si todavia no se calculo, el mapa
    sale igual que antes y el tooltip muestra solo el nombre: la consulta es un agregado al
    mapa, no una condicion para dibujarlo.

    El numero viene YA ESCRITO, con su unidad, como todo el texto de este sitio: un "12" al
    lado de "Rutas nacionales" no dice si son kilometros o rutas. Y un departamento sin nada
    de esa capa trae su texto y no un hueco: hay departamentos sin una sola ruta nacional, y
    eso es un dato, no un dato que falta.
    """
    datos = cap_dep.leer()
    if not datos:
        return {}
    catalogos = {}
    for ruta, _carpeta in cap_dep.CATALOGOS:
        cat = pr.cargar_yaml(ruta) or {}
        catalogos.update(((cat.get("publicacion") or {}).get("capas") or {}))
    salida = {}
    deptos_geo = None
    for declarada in spec["paneles"]["mapa-capas"]["capas"]:
        cid = declarada["id"]
        if cid not in datos:
            continue
        dicho = catalogos.get(cid) or {}
        es_km = datos[cid]["medida"] == "km"
        porDepto = datos[cid]["por_departamento"]
        # Una capa que se publica FILTRADA (`solo:`, el ferrocarril operativo) no puede decir
        # en el cartel del departamento los km o las estaciones que el mapa no dibuja: se
        # reparte de nuevo, aca, con los rasgos que quedan y la MISMA rutina que calculo el CSV
        # (son una docena de tramos y cinco puntos).
        if isinstance(declarada, dict) and declarada.get("solo"):
            solo = solo_de_capa(spec["id"], "mapa-capas", cid, declarada["solo"])
            rasgos = filtrar_rasgos(
                rasgos_de_capa(catalogo_capas()["capas"][cid]["origen"])["features"], solo)
            if deptos_geo is None:
                deptos_geo = cap_dep.cargar_departamentos(RAIZ)
            if es_km:
                repartido = cap_dep.largo_por_departamento(
                    deptos_geo, rasgos, cap_dep.APERTURA.get(cid))[0]
            else:
                repartido = cap_dep.puntos_por_departamento(deptos_geo, rasgos)[0]
            porDepto = {}
            for (geo_id, valor), cuanto in repartido.items():
                porDepto.setdefault(geo_id, {})[valor] = cuanto
        textos = {}
        for geo_id in ctx.geo.deptos:
            valores = porDepto.get(geo_id)
            if not valores:
                textos[geo_id] = "sin trazas" if es_km else "ninguna"
                continue
            total = sum(valores.values())
            textos[geo_id] = ((pr.fmt_numero(total, 1) + " km") if es_km
                              else pr.fmt_numero(total, 0))
        salida[cid] = {"etiqueta": dicho.get("etiqueta") or cid, "deptos": textos}
    return salida


def panel_mapa_capas(ctx, spec):
    """El mapa de la portada: los departamentos de fondo NEUTRO (no es un mapa de calor) y las
    capas del IGN encima. Las capas no viajan aca: las dibuja el navegador desde el catalogo
    del tablero, y el control para prenderlas lo arma la pagina."""
    declarado = spec["paneles"]["mapa-capas"]
    en_la_pagina = [p for p in spec["paneles"]["orden"] if p["id"] == "mapa-capas"]
    con_pais = any(bool(p.get("pais")) for p in en_la_pagina)
    # `zoom_maximo` (JC, 27-nov-2026, backlog 142: "permitir mas zoom"): veces el encuadre de
    # la provincia. Va en `paneles.orden`, junto con `zoom`, porque es el tope de ese gesto. Sin
    # declararlo, el payload no cambia y el tope es el de siempre (`geoDeMapa`, cliente/capas.js).
    zoom_maximo = None
    for p in en_la_pagina:
        if "zoom_maximo" in p:
            zoom_maximo = p["zoom_maximo"]
            if (not p.get("zoom") or isinstance(zoom_maximo, bool)
                    or not isinstance(zoom_maximo, (int, float)) or zoom_maximo <= 1):
                raise pr.ErrorDeProtocolo(
                    "El mapa de %s declara `zoom_maximo: %r`: tiene que ser un numero mayor que "
                    "1 y el panel tiene que llevar `zoom: true`." % (spec["id"], zoom_maximo))
    extras = {}
    if zoom_maximo is not None:
        extras["zoom_maximo"] = zoom_maximo
    compatibilidad = compatibilidad_de_capas(spec)
    if compatibilidad:
        extras["compatibilidad"] = compatibilidad
    pie_capas = pie_de_mapa_de_capas(spec, con_pais)
    if pie_capas:
        extras["pie_capas"] = pie_capas
    return dict(extras, **{
            "titulo": declarado["titulo"], "subtitulo": declarado.get("subtitulo", ""),
            "pie": ctx.fuente("mapa_base"), "geojson": GEOJSON,
            "aspecto": aspecto_mapa(), "relacion": relacion_mapa(),
            # `zoom`: rueda, pellizco y arrastre sobre la cartografia (JC, 15-nov-2026:
            # "pudiendo hacer zoom al maximo"). Se declara en `paneles.orden`, que es donde
            # viven las decisiones de LAYOUT, porque decide dos cosas a la vez: el gesto (lo
            # lee `pintarMapaCapas` de este payload) y el ALTO de la caja (un mapa que se
            # recorre ocupa la pagina: `data-con-zoom`, que sale del panel de la PAGINA y no
            # del dato). Declararlo en dos lados seria dos fuentes de verdad para lo mismo.
            # Sobre un mapa de calor el encuadre sigue fijo, que es como JC valido esas maquetas.
            "zoom": any(bool(p.get("zoom")) for p in spec["paneles"]["orden"]
                        if p["id"] == "mapa-capas"),
            # "Mostrar todo el pais" (pedido de la usuaria del 25-nov-2026, el boton que tienen
            # los mapas de AgroClima). Se declara en `paneles.orden`, igual que `zoom` y
            # `visor`, porque decide dos cosas a la vez: la casilla de la barra -que la dibuja
            # el servidor desde el panel de la PAGINA- y el mapa base que el navegador registra
            # cuando la prenden, que es esto. Sin declararlo, el payload no cambia.
            "mapa_pais": ({"geojson": GEOJSON_PAIS, "aspecto": _pais()["aspecto"],
                           "relacion": _pais()["relacion"],
                           # El nombre de cada provincia, para el rotulo y el cartel del mapa
                           # base: con el boton prendido las regiones del mapa son las
                           # provincias y no los departamentos.
                           "provincias": _pais()["provincias"]}
                          if con_pais else None),
            "deptos": [{"id": g, "nombre": ctx.nombre(g)} for g in ctx.geo.deptos],
            # Donde va escrito el nombre de cada departamento. Hace falta desde que la division
            # departamental se dibuja ENCIMA de las capas (21-nov-2026): arriba los nombres ya
            # no los pone el componente `geo` de ECharts -que elegia solo el punto- sino una
            # serie nuestra, y el punto se calcula en el build (`rotulos_departamentos`).
            # El NOMBRE sale de la dimension, igual que el del cartel y el de los cuadros
            # (del GeoJSON sale solo el punto): si no, el mapa escribiria "Alberdi" donde el
            # resto del sitio dice "ALBERDI".
            "rotulos_deptos": [dict(r, nombre=ctx.nombre(r["id"]))
                               for r in rotulos_departamentos()],
            # RF25: el valor de cada capa POR DEPARTAMENTO, para que el visitante pueda elegir
            # uno y consultarlos. Viajan los de todas las capas que la pagina declara -son 304
            # numeros, nada- y el navegador muestra los de las capas PRENDIDAS: cuales estan
            # prendidas lo decide el visitante, asi que no se puede resolver aca.
            "por_departamento": valores_por_departamento(ctx, spec)})


def panel_tabla_red_vial(ctx, spec):
    declarado = spec["paneles"]["tabla-red-vial"]
    calzadas = declarado["calzadas"]
    filas = []
    for fila in declarado["filas"]:
        valores = [ctx.km_de(fila["capa"], c) for c in calzadas]
        resto = ctx.km_de(fila["capa"]) - sum(valores)
        if abs(resto) > 0.001:
            raise pr.ErrorDeProtocolo(
                "La capa %s tiene tramos con una calzada que no esta en %s: no cierra la tabla."
                % (fila["capa"], calzadas))
        filas.append({"celdas": [fila["rotulo"]] + [_km(v) for v in valores]
                      + [_km(ctx.km_de(fila["capa"]))]})
    capas = [f["capa"] for f in declarado["filas"]]
    total = {"celdas": [declarado["rotulo_total"]]
             + [_km(sum(ctx.km_de(c, x) for c in capas)) for x in calzadas]
             + [_km(sum(ctx.km_de(c) for c in capas))], "actual": True}
    return {"titulo": declarado["titulo"], "subtitulo": declarado["subtitulo"],
            "pie": ctx.fuente("red_vial"),
            "columnas": [{"etiqueta": "Jerarquía", "num": False}]
                        + [{"etiqueta": c, "num": True} for c in calzadas]
                        + [{"etiqueta": "Total", "num": True}],
            "filas": [total] + filas}


def panel_tabla_ferrocarril(ctx, spec):
    declarado = spec["paneles"]["tabla-ferrocarril"]
    estados = declarado["estados"]
    conocidos = set(estados)
    raros = sorted({e["estado"] for e in ctx.estaciones} - conocidos
                   | {x for (c, x) in ctx.km if c == "ferrocarril"} - conocidos)
    if raros:
        raise pr.ErrorDeProtocolo("El ferrocarril trae estados que la tabla no lista: %s" % raros)
    filas = [{"celdas": [estado, _km(ctx.km_de("ferrocarril", estado)),
                         pr.fmt_numero(sum(1 for e in ctx.estaciones if e["estado"] == estado), 0)]}
             for estado in estados]
    total = {"celdas": [declarado["rotulo_total"], _km(ctx.km_de("ferrocarril")),
                        pr.fmt_numero(len(ctx.estaciones), 0)], "actual": True}
    return {"titulo": declarado["titulo"], "subtitulo": declarado["subtitulo"],
            "pie": ctx.fuente("ferrocarril"),
            "columnas": [{"etiqueta": "Estado", "num": False},
                         {"etiqueta": "Km de vía", "num": True},
                         {"etiqueta": "Estaciones", "num": True}],
            "filas": [total] + filas}


def panel_tabla_tendido(ctx, spec):
    """Km de linea electrica por NIVEL de tension (JC, 15-nov-2026).

    El nivel se escribe tal cual lo trae el CFEE y sin unidad: la fuente no documenta en que
    unidad esta su campo `tension` (configs/dims/capas-energia.yaml, advertencias_para_jc).
    """
    declarado = spec["paneles"]["tabla-tendido"]
    niveles = [str(n) for n in declarado["niveles"]]
    presentes = {x for (c, x) in ctx.km if c == "tendido-media-tension"}
    raros = sorted(presentes - set(niveles))
    if raros:
        raise pr.ErrorDeProtocolo(
            "El tendido electrico trae los niveles de tension %s, que la tabla no lista. Un "
            "nivel nuevo se agrega en `paneles.tabla-tendido.niveles`." % raros)
    filas = [{"celdas": [declarado["rotulo_fila"].replace("{nivel}", nivel),
                         _km(ctx.km_de("tendido-media-tension", nivel))]}
             for nivel in niveles]
    total = {"celdas": [declarado["rotulo_total"], _km(ctx.km_de("tendido-media-tension"))],
             "actual": True}
    return {"titulo": declarado["titulo"], "subtitulo": declarado["subtitulo"],
            "pie": ctx.fuente("tendido"),
            "columnas": [{"etiqueta": declarado["rotulo_columna"], "num": False},
                         {"etiqueta": "Km de línea", "num": True}],
            "filas": [total] + filas}


#  id del panel -> quien lo arma. La pagina declara en `paneles.orden` cuales quiere: desde el
#  17-nov-2026 la de Infraestructura es SOLO el mapa (JC, 15-nov: "que el mapa ocupe toda la
#  pagina"), y los tres cuadros de km quedan listos para cuando los pida.
PANELES_RED_VIAL = {
    "mapa-capas": panel_mapa_capas,
    "tabla-red-vial": panel_tabla_red_vial,
    "tabla-ferrocarril": panel_tabla_ferrocarril,
    "tabla-tendido": panel_tabla_tendido,
}


def construir_tablero_red_vial(ctx, spec):
    tablero = tablero_base(ctx, spec, [])
    paneles = {}
    for declarado in spec["paneles"]["orden"]:
        id_panel = declarado["id"]
        if id_panel not in PANELES_RED_VIAL:
            raise pr.ErrorDeProtocolo(
                "El tablero %s pide el panel %r, que la familia capas-ign no sabe armar. "
                "Conocidos: %s" % (spec["id"], id_panel, ", ".join(sorted(PANELES_RED_VIAL))))
        paneles[id_panel] = PANELES_RED_VIAL[id_panel](ctx, spec)
    tablero["combos"][""] = {"kpis": indicadores_red_vial(ctx, spec), "paneles": paneles}
    return tablero


def _nombre_evento(ctx, spec, evento):
    return (spec["paneles"]["mapa"].get("rotulo_total", "Total") if evento == TOTAL_EVENTOS
            else evento)


def indicadores_amenazas(ctx, spec):
    entero = lambda v: (pr.fmt_numero(v, 0), "")
    total = ctx.total_registros()
    salida = []
    for decl in spec["indicadores"]:
        tipo = decl["indicador"]
        if tipo == "total":
            kpi = indicador(decl["etiqueta"], total, "registros", tipo, None, None, formato=entero)
        elif tipo == "evento_principal":
            evento = ctx.eventos[0]
            valor = ctx.total_evento[evento]
            kpi = indicador(decl["etiqueta"].replace("{evento}", evento), valor, "registros",
                            tipo, None, None, formato=entero)
            if decl.get("nota"):
                kpi["nota"] = decl["nota"].replace("{pct}", pr.fmt_pct(valor / total * 100, 1))
        elif tipo == "lider":
            geo = sorted(ctx.geo.deptos, key=lambda g: (-ctx.registros_de(g, TOTAL_EVENTOS),
                                                         pr.clave_alfabetica(ctx.nombre(g))))[0]
            kpi = indicador(decl["etiqueta"].replace("{departamento}", ctx.nombre(geo)),
                            ctx.registros_de(geo, TOTAL_EVENTOS), "registros", tipo, None, None,
                            formato=entero)
        elif tipo == "tipos":
            kpi = indicador(decl["etiqueta"], len(ctx.eventos), "", tipo, None, None,
                            formato=entero)
            kpi["nota"] = "de %d que releva DESINVENTAR" % len(ctx.desinventar["eventos"])
        else:
            raise pr.ErrorDeProtocolo("Indicador %r desconocido en %s" % (tipo, spec["id"]))
        salida.append(kpi)
    return salida


def panel_mapa_amenazas(ctx, spec, evento):
    """Mapa de calor de los registros por departamento. La rampa la fija el TIPO de variable
    (`registros_eventos`); la categoria del IGN no se usa (backlog 105)."""
    declarado = spec["paneles"]["mapa"]
    unidad = declarado["unidad"]
    deptos = []
    for geo in ctx.geo.deptos:
        valor = ctx.registros_de(geo, evento)
        fila = ctx.registros[geo]
        if evento == TOTAL_EVENTOS:
            filas = [["Registros 1970-2015", pr.fmt_numero(valor, 0)]] + [
                [e, pr.fmt_numero(fila["eventos"][e], 0)]
                for e in ctx.eventos if fila["eventos"][e]]
        else:
            filas = [[evento, pr.fmt_numero(valor, 0)],
                     ["Total de registros", pr.fmt_numero(fila["registros"], 0)]]
        deptos.append({"id": geo, "nombre": ctx.nombre(geo), "v": valor, "filas": filas,
                       "t": pr.fmt_numero(valor, 0)})
    escala = pr.quintiles([d["v"] for d in deptos])
    rampa = ctx.colores.rampa("registros")
    for fila in deptos:
        fila["color"] = rampa[min(pr.clase_de(fila["v"], escala["cortes"]), len(rampa)) - 1]
    nombre = _nombre_evento(ctx, spec, evento)
    return {
        "titulo": declarado["titulo"].replace(
            "{evento}", "todos los eventos" if evento == TOTAL_EVENTOS else nombre.lower()),
        "subtitulo": "En cantidad de %s" % unidad, "pie": ctx.fuente("desinventar"),
        "geojson": GEOJSON, "accion": None, "accion_con_departamento": None,
        "selecciona": False, "ficha": None, "rotulos": bool(declarado.get("rotulos_departamento")),
        "aspecto": aspecto_mapa(), "relacion": relacion_mapa(),
        "deptos": deptos, "unidad": unidad,
        "escala": escala_del_panel_mapa(ctx, deptos, escala, rampa, unidad),
        "total": "Total provincial: %s %s" % (pr.fmt_numero(ctx.total_registros(evento), 0),
                                              unidad),
    }


def panel_tabla_eventos_departamento(ctx, spec):
    declarado = spec["paneles"]["tabla-eventos-departamento"]
    eventos = ctx.eventos
    deptos = sorted(ctx.geo.deptos, key=lambda g: pr.clave_alfabetica(ctx.nombre(g)))

    def celda(valor):
        return "–" if not valor else pr.fmt_numero(valor, 0)

    filas = [{"celdas": [declarado["rotulo_total"], celda(ctx.total_registros())]
                        + [celda(ctx.total_evento[e]) for e in eventos], "actual": True}]
    for geo in deptos:
        fila = ctx.registros[geo]
        filas.append({"geo": geo, "celdas": [ctx.nombre(geo), celda(fila["registros"])]
                      + [celda(fila["eventos"][e]) for e in eventos]})
    return {"titulo": declarado["titulo"], "subtitulo": declarado["subtitulo"],
            "pie": ctx.fuente("desinventar"),
            "nota": "El guion es cero: ningún registro de ese evento en ese departamento.",
            "columnas": [{"etiqueta": "Departamento", "num": False},
                         {"etiqueta": "Total", "num": True}]
                        + [{"etiqueta": e, "num": True} for e in eventos],
            "filas": filas}


def panel_anillo_eventos(ctx, spec):
    declarado = spec["paneles"]["anillo-eventos"]
    partes, total = _top_y_resto([(e, ctx.total_evento[e]) for e in ctx.eventos],
                                 int(declarado.get("cuantos", 5)), rotulo="Otros eventos")
    colores = ctx.colores.por_categoria([n for n, _ in partes], respetar_orden=True)
    centro, prefijo = pr.fmt_compacto(total)
    resto = [e for e in ctx.eventos if e not in dict(partes)]
    return {"titulo": declarado["titulo"], "subtitulo": "En cantidad de registros",
            "pie": ctx.fuente("desinventar"),
            "nota": ("Otros eventos: %s." % ", ".join(
                "%s (%s)" % (e.lower(), pr.fmt_numero(ctx.total_evento[e], 0)) for e in resto)
                     if resto else ""),
            "centro": centro, "centro_unidad": (prefijo + " registros").strip(),
            "centro_nota": "total provincial",
            "porciones": [{"n": n, "v": v, "t": pr.fmt_numero(v, 0) + " registros",
                           "pct": pr.fmt_pct(v / total * 100, 1), "color": colores[n]}
                          for n, v in partes]}


def panel_tabla_sinagir(ctx, spec):
    declarado = spec["paneles"]["tabla-sinagir"]
    sinagir = ctx.sinagir
    nota = " ".join(declarado["nota"].split())
    nota = (nota.replace("{categoria}", sinagir["categoria_ign"])
                .replace("{sumatoria}", pr.fmt_numero(sinagir["sumatoria"], 0)))
    return {"titulo": declarado["titulo"], "subtitulo": declarado["subtitulo"],
            "pie": ctx.fuente("sinagir"), "nota": nota,
            "columnas": [{"etiqueta": "Amenaza", "num": False},
                         {"etiqueta": "Nivel", "num": True}],
            "filas": [{"celdas": [a["amenaza"], pr.fmt_numero(a["nivel"], 0)]}
                      for a in sinagir["amenazas"]]}


def construir_tablero_amenazas(ctx, spec):
    opciones = [TOTAL_EVENTOS] + ctx.eventos
    filtro = {"id": "evento", "etiqueta": "Evento", "zona": "panel", "panel": "mapa",
              "opciones": [{"v": e, "t": _nombre_evento(ctx, spec, e)} for e in opciones],
              "defecto": TOTAL_EVENTOS}
    tablero = tablero_base(ctx, spec, [filtro])
    kpis = indicadores_amenazas(ctx, spec)
    fijos = {"tabla-eventos-departamento": panel_tabla_eventos_departamento(ctx, spec),
             "anillo-eventos": panel_anillo_eventos(ctx, spec),
             "tabla-sinagir": panel_tabla_sinagir(ctx, spec)}
    for evento in opciones:
        paneles = dict(fijos)
        paneles["mapa"] = panel_mapa_amenazas(ctx, spec, evento)
        tablero["combos"][evento] = {"kpis": kpis, "paneles": paneles}
    return tablero


# ==========================================================================
# Reglas de presentacion que declara el SPEC y valen para cualquier tablero (13-oct-2026,
# revision de ganaderia contra la maqueta "Maqueta Ganad VF")
# ==========================================================================
def _paneles_del_tablero(tablero):
    """Todos los paneles armados de un tablero: los de cada combo y los de su capa
    departamental (por combo y los `comunes`). Es por donde pasan las reglas de abajo."""
    for combo in tablero["combos"].values():
        yield from combo.get("paneles", {}).items()
    for dto in (tablero.get("capa_departamental") or {}).values():
        for combo in dto.get("combos", {}).values():
            yield from combo.get("paneles", {}).items()
        yield from (dto.get("comunes") or {}).items()


def _kpis_del_tablero(tablero):
    for combo in tablero["combos"].values():
        yield combo
    for dto in (tablero.get("capa_departamental") or {}).values():
        for combo in dto.get("combos", {}).values():
            yield combo


def aplicar_reglas_del_spec(ctx, tablero):
    """Lo que el spec declara sobre la PRESENTACION y no sobre el dato:

    - `kpis_sin_variacion: true`: las tarjetas no llevan "vs <anio anterior>". JC no la
      dibuja en ninguna de sus 21 hojas de ganaderia ("sacar la variacion donde JC no la
      dibuja", 13-oct-2026).
    - `tarjeta_datos`: la primera tarjeta de la banda, "Datos 2025" con el icono de la
      especie, como la dibuja JC a la izquierda de sus KPIs. El anio es el de la combinacion
      (o el unico de la pagina, si no tiene selector de anio). Un `nombre` fijo la convierte
      en el encabezado de la hoja ("Indicadores bovinos 2025", con `detalle`).
    - `paneles.<id>.fuente`: la cita al pie de ESE cuadro, literal de la maqueta ("Fuente:
      MAGyP - ARCA"). Pisa la que arma el build con el organismo del mart. Donde JC cita
      distinto que la config de la base se sigue a JC y la duda va al backlog.
    """
    spec = tablero["spec"]
    if spec.get("indicadores") == []:
        # Una hoja sin banda de KPIs (la "GanBov IN" de JC): ningun combo lleva `kpis`, que es
        # como `verificar_tablero` distingue "sin tarjetas" de "la tarjeta salio vacia".
        for combo in _kpis_del_tablero(tablero):
            combo.pop("kpis", None)
    if spec.get("kpis_sin_variacion"):
        for combo in _kpis_del_tablero(tablero):
            for kpi in combo.get("kpis") or []:
                kpi["var"] = None
    tarjeta = spec.get("tarjeta_datos")
    if tarjeta:
        icono = ruta_icono("color", tarjeta["icono"]) if tarjeta.get("icono") else None
        con_anio = any(f["id"] == "anio" for f in tablero["filtros"])
        fijo = getattr(ctx, "anio_defecto", None)
        rotulo = getattr(ctx, "rotulo_anio", None)
        for clave, combo in tablero["combos"].items():
            anio = clave.split("|")[0] if con_anio else str(fijo)
            if rotulo and anio.isdigit():
                anio = rotulo(int(anio))
            plantilla = tarjeta.get("nombre") or "Datos {anio}"
            combo["contexto"] = {"nombre": plantilla.replace("{anio}", anio),
                                 "detalle": tarjeta.get("detalle", ""), "icono": icono}
    fuentes = {i: d["fuente"] for i, d in (spec.get("paneles") or {}).items()
               if isinstance(d, dict) and d.get("fuente")
               and not i.startswith(("imagen-", "texto-", "cifras-"))}
    if fuentes:
        for id_panel, panel in _paneles_del_tablero(tablero):
            if id_panel in fuentes and not panel.get("vacio"):
                panel["pie"] = fuentes[id_panel]


def nombres_de_presentacion(navegacion, rama):
    """Los nombres de departamento que la RAMA publica distinto que dim_geo.

    dim_geo canoniza "LA BANDA" como "BANDA" (por alias, y asi tiene que seguir: es lo que
    hace cerrar los cruces entre bases). JC la escribe "La Banda" y la ordena entre Juan F.
    Ibarra y Loreto; el sitio la publicaba "BANDA", en la B. Se resuelve en la presentacion:
    `ramas.<rama>.nombres_departamento` en site/navegacion.yaml.
    """
    for r in navegacion.get("ramas") or []:
        if r.get("id") == rama:
            return r.get("nombres_departamento") or {}
    return {}


def renombrar_departamentos(ctx, nombres):
    """Aplica los nombres de presentacion a los diccionarios de nombres del contexto (los de
    sus hechos, su dim_geo, sus sub-contextos). Es idempotente y no toca el mart: los
    cuadros ordenan por el nombre que muestran, asi que tambien cambia el orden."""
    if not nombres:
        return
    vistos = set()

    def tocar(objeto):
        dic = getattr(objeto, "nombre", None)
        if isinstance(dic, dict) and id(dic) not in vistos:
            vistos.add(id(dic))
            for geo, nombre in list(dic.items()):
                if nombre in nombres:
                    dic[geo] = nombres[nombre]

    for atributo in ("hechos", "geo", "tambos", "comparado"):
        objeto = getattr(ctx, atributo, None)
        if objeto is not None:
            tocar(objeto)
    for sub in (getattr(ctx, "de", None) or {}).values() if isinstance(
            getattr(ctx, "de", None), dict) else ():
        tocar(sub.hechos)


# ==========================================================================
# AgroClima (maqueta de JC "0000000000 Maqueta Clima 1.xlsx", 14-oct-2026)
# ==========================================================================
# Tres clases de pagina, todas en la seccion `agroclima` (site/navegacion.yaml):
#   - la portada: tarjetas con miniatura que llevan a cada pagina (`construir_tablero_agroclima`);
#   - "Estaciones agrometeorologicas INTA": la base 111, dato diario del ultimo anio por
#     estacion, con un mapa que hace de selector (`construir_tablero_estaciones`);
#   - seis galerias de mapas de SEPA-INTA y de la ORA (`construir_galeria_clima`), el mismo
#     tipo de vista `galeria` de los mapas forrajeros con dos agregados: el mapa mas reciente
#     en grande con la definicion del producto al lado, y la grilla por FILAS (una por fecha,
#     una columna por cultivo) para la ORA.
# Lectura completa de la maqueta en docs/maqueta-clima.md.
VARIABLES_CLIMA = os.path.join(DIR_CONFIGS, "dims", "variables-clima.yaml")
MESES_CLIMA_CORTOS = ["ene", "feb", "mar", "abr", "may", "jun",
                      "jul", "ago", "sep", "oct", "nov", "dic"]
# La miniatura de la tarjeta de las estaciones (la dibuja el build, ver `svg_de_estaciones`).
SVG_ESTACIONES = "clima/estaciones-mini.svg"


def _fecha_corta(fecha):
    return "%02d/%02d/%d" % (fecha.day, fecha.month, fecha.year)


class ContextoAgroclima:
    """El contexto de la rama AgroClima. Lee el mart de clima diario (base 111) y dim_geo; las
    galerias no leen ningun mart: publican imagenes de site/assets/clima/."""

    familia = "agroclima"

    def __init__(self, con):
        import datetime
        self.protocolo = pr.cargar_protocolo()
        self.comunes = pr.cargar_comunes(self.familia)
        self.theme = pr.cargar_theme()
        self.navegacion = pr.cargar_yaml(os.path.join(DIR_SITE, "navegacion.yaml"))
        self.colores = pr.Colores(self.protocolo, self.comunes, self.theme)
        self.notas = self.comunes["notas_metodologicas"]
        self.geo = _Geo(con)
        self.hechos = self.geo
        decl = self.comunes["estaciones"]
        self.decl = decl
        # Las columnas de la tabla son las `en_maqueta` 1..11 del diccionario, en ese orden. Si
        # alguien cambia una de las dos listas sin la otra, se corta aca: la tabla tiene que ser
        # la de JC.
        diccionario = pr.cargar_yaml(VARIABLES_CLIMA)["variables"]
        en_maqueta = sorted((d["en_maqueta"], v) for v, d in diccionario.items()
                            if d.get("en_maqueta"))
        if [v for _, v in en_maqueta] != list(decl["columnas"]):
            raise pr.ErrorDeProtocolo(
                "Las columnas de _comunes-agroclima (estaciones.columnas) no son las `en_maqueta` "
                "1..11 de configs/dims/variables-clima.yaml, en ese orden.")
        self.columnas = list(decl["columnas"])
        self.variable = {v: diccionario[v] for v in self.columnas}
        self.clima = cl.ClimaDiario(con, self.columnas, decl["ventana_dias"])
        estaciones = self.clima.estaciones
        if decl["por_defecto"] not in estaciones:
            raise pr.ErrorDeProtocolo("La estacion por defecto %r no esta en la base 111."
                                      % decl["por_defecto"])
        self.fuera = {}
        for item in decl.get("fuera_del_ultimo_anio") or []:
            if item["estacion_id"] not in estaciones:
                raise pr.ErrorDeProtocolo("fuera_del_ultimo_anio nombra la estacion %r, que no "
                                          "esta en la base 111." % item["estacion_id"])
            self.fuera[item["estacion_id"]] = item
        if decl["por_defecto"] in self.fuera:
            raise pr.ErrorDeProtocolo("La estacion por defecto no puede estar fuera del anio.")
        # Los recortes del control de calidad: se validan contra la base y el diccionario, y se
        # guardan con sus fechas ya convertidas. Un recorte que nombra algo que no existe corta
        # la corrida (no se publica un "S/D" que no se sabe de donde sale).
        self.recortes = []
        for r in decl.get("recortes") or []:
            if r["estacion_id"] not in estaciones:
                raise pr.ErrorDeProtocolo("Un recorte nombra la estacion %r, que no esta en la "
                                          "base 111." % r["estacion_id"])
            for v in r["variables"]:
                if v not in self.variable:
                    raise pr.ErrorDeProtocolo("Un recorte nombra la variable %r, que no es una "
                                              "columna de la tabla." % v)
            desde = r["desde"] if isinstance(r["desde"], datetime.date) else \
                datetime.date.fromisoformat(str(r["desde"]))
            hasta = r.get("hasta")
            if hasta is not None and not isinstance(hasta, datetime.date):
                hasta = datetime.date.fromisoformat(str(hasta))
            self.recortes.append(dict(r, desde=desde, hasta=hasta))
        # Las estaciones en orden alfabetico de su nombre corto (el de la maqueta).
        self.orden = sorted(estaciones, key=lambda e: pr.clave_alfabetica(estaciones[e]["nombre"]))

    def pie(self, spec=None):
        esperado = self.comunes["fuente"]["organismo_esperado"]
        if self.clima.fuentes != [esperado]:
            raise pr.ErrorDeProtocolo("AgroClima espera fuente %r y el mart de clima trae %r"
                                      % (esperado, self.clima.fuentes))
        return self.comunes["fuente"]["pie"]

    def notas_de(self, spec, extra=()):
        ids = list(spec.get("notas_metodologicas") or []) + list(extra)
        return [{"titulo": self.notas[i]["titulo"], "texto": limpiar(self.notas[i]["texto"])}
                for i in ids if i in self.notas]

    def nombre(self, eid):
        return self.clima.estaciones[eid]["nombre"]

    def recorte_de(self, eid, fecha, variable):
        """El recorte del control de calidad que tapa ese dato, o None."""
        for r in self.recortes:
            if (r["estacion_id"] == eid and variable in r["variables"] and fecha >= r["desde"]
                    and (r["hasta"] is None or fecha <= r["hasta"])):
                return r
        return None

    def visibles(self, eid):
        """Las columnas que ESA estacion mide (las que no mide no tienen columna)."""
        return [v for v in self.columnas if v in self.clima.mide[eid]]

    def no_mide(self, eid):
        return [v for v in self.columnas if v not in self.clima.mide[eid]]

    def rango(self, eid):
        """(primer, ultimo) dia de la ventana con algun dato de la estacion, o None."""
        dias = self.clima.dias_con_dato(eid)
        return (dias[0], dias[-1]) if dias else None

    def texto(self, valor):
        return pr.fmt_numero(valor, self.decl["decimales"])

    def encabezado(self, variable):
        """La etiqueta de la columna con su unidad: la de JC si la dio, o la marca de "unidad a
        confirmar" (reporte entrega-03, punto 9)."""
        d = self.variable[variable]
        if d.get("unidad"):
            return "%s (%s)" % (d["etiqueta"], d["unidad"])
        return d["etiqueta"] + self.decl["marca_sin_unidad"]


def filtro_estacion(ctx):
    return {"id": "estacion", "etiqueta": "Estación", "zona": "panel", "panel": "mapa-estaciones",
            "opciones": [{"v": str(e), "t": ctx.nombre(e)} for e in ctx.orden],
            "defecto": str(ctx.decl["por_defecto"])}


def _con_estacion(plantilla, ctx, eid, desde=None, hasta=None):
    return titulo_literal(plantilla, estacion=ctx.nombre(eid),
                          ESTACION=ctx.nombre(eid).upper(),
                          desde=_fecha_corta(desde) if desde else "",
                          hasta=_fecha_corta(hasta) if hasta else "")


def _leyenda_fuera(ctx, eid):
    item = ctx.fuera.get(eid)
    if not item:
        return ""
    ultimo = ctx.clima.estaciones[eid]["ultimo_dato"]
    return item["leyenda"].replace("{ultimo_dato}", _fecha_corta(ultimo))


def panel_mapa_estaciones(ctx, spec, eid):
    """El mapa de la provincia con las estaciones como puntos: es el SELECTOR de la pagina
    ("Seleccione Estación Agrometeorológica", JC). Los departamentos van de fondo neutro (no
    es un mapa de calor) y sin nombre, como en la maqueta; el nombre esta en el tooltip.
    El departamento de cada estacion NO se usa: es una propuesta sin verificar (reporte
    entrega-03, punto 22). Lo que manda es la coordenada de la hoja "Estaciones"."""
    declarado = spec["paneles"]["mapa-estaciones"]
    estaciones = []
    for e in ctx.orden:
        meta = ctx.clima.estaciones[e]
        leyenda = _leyenda_fuera(ctx, e)
        filas = [["Estación INTA", meta["nombre_inta"] or meta["nombre"]],
                 ["Localidad", meta["localidad"] or "S/D"]]
        if meta["primer_dato"]:
            filas.append(["Período cubierto", "%s al %s" % (_fecha_corta(meta["primer_dato"]),
                                                           _fecha_corta(meta["ultimo_dato"]))])
        if leyenda:
            filas.append(["Último año", leyenda])
        estaciones.append({
            "id": str(e), "nombre": meta["nombre"],
            "rotulo": (titulo_literal(declarado["rotulo_fuera"], estacion=meta["nombre"],
                                      leyenda=leyenda) if leyenda else meta["nombre"]),
            "fuera": bool(leyenda),
            "lon": meta["longitud"], "lat": meta["latitud"], "filas": filas,
        })
    return {"titulo": declarado["titulo"], "subtitulo": declarado.get("subtitulo", ""),
            "pie": ctx.pie(), "geojson": GEOJSON, "aspecto": aspecto_mapa(),
            "relacion": relacion_mapa(), "elegida": str(eid),
            "deptos": [{"id": g, "nombre": ctx.geo.nombre.get(g, g)} for g in ctx.geo.deptos],
            "estaciones": estaciones}


def panel_definiciones(ctx, spec, eid):
    """Las definiciones de JC de las variables que ESTA estacion muestra, una sola vez por
    titulo (las tres temperaturas de abrigo comparten parrafo, como en la maqueta)."""
    declarado = spec["paneles"]["texto-definiciones"]
    titulos = ctx.decl["titulos_de_definicion"]
    parrafos, vistos = [], set()
    for v in ctx.visibles(eid):
        titulo = titulos[v]
        texto = ctx.variable[v].get("definicion")
        if titulo in vistos or not texto:
            continue
        vistos.add(titulo)
        # El texto va tal cual lo escribio JC; solo se juntan los dobles espacios que dejo la
        # coma perdida al pegarlo (variables-clima.yaml, `definicion`): son espacios, no
        # palabras, y en HTML se verian como uno igual.
        parrafos.append({"titulo": titulo, "texto": " ".join(texto.split()), "aparte": True})
    return {"titulo": declarado["titulo"], "subtitulo": "", "pie": ctx.pie(),
            "parrafos": parrafos}


def _nota_de_tabla(ctx, eid, visibles, rango):
    import datetime
    partes = []
    no_mide = ctx.no_mide(eid)
    if no_mide:
        partes.append("No se mide en esta estación: %s." % ", ".join(
            pr.minuscula_inicial(ctx.variable[v]["etiqueta"]) for v in no_mide))
    # Una variable que la estacion SI mide (tiene datos en su historia) pero que no trae ni un
    # dato en el periodo de la tabla: la columna queda entera en S/D y se dice por que.
    dias = (rango[1] - rango[0]).days + 1
    vacias = [v for v in visibles
              if not any(ctx.clima.dato(eid, rango[0] + datetime.timedelta(days=i), v)
                         is not None for i in range(dias))]
    if vacias:
        partes.append("Sin ningún dato en el período: %s." % ", ".join(
            pr.minuscula_inicial(ctx.variable[v]["etiqueta"]) for v in vacias))
    for r in ctx.recortes:
        if r["estacion_id"] != eid:
            continue
        variables = [v for v in r["variables"] if v in visibles]
        if not variables:
            continue
        cuando = ("todo el período" if r["desde"] <= ctx.clima.desde
                  else "desde el %s" % _fecha_corta(r["desde"]))
        if r["hasta"] is not None:
            cuando += " hasta el %s" % _fecha_corta(r["hasta"])
        partes.append("S/D por control de calidad en %s, %s: %s" % (
            ", ".join(pr.minuscula_inicial(ctx.variable[v]["etiqueta"]) for v in variables),
            cuando, limpiar(r["motivo"])))
    if rango and rango[1] < ctx.clima.hasta:
        partes.append("Último dato de la estación: %s." % _fecha_corta(rango[1]))
    if any(not ctx.variable[v].get("unidad") for v in visibles):
        partes.append(ctx.decl["nota_sin_unidad"])
    return " ".join(partes)


def panel_tabla_diaria(ctx, spec, eid, rango):
    """Año | Mes | Día y las variables que la estacion mide, un renglon por dia, del primer al
    ultimo dia con dato de la estacion dentro del anio publicado. Un dia que la hoja no trae
    tambien tiene su renglon, en "S/D": el hueco se tiene que ver."""
    import datetime
    declarado = spec["paneles"]["tabla-diaria"]
    visibles = ctx.visibles(eid)
    columnas = ([{"etiqueta": "Año"}, {"etiqueta": "Mes"}, {"etiqueta": "Día", "num": True}]
                + [{"etiqueta": ctx.encabezado(v), "num": True} for v in visibles])
    filas = []
    fecha = rango[0]
    while fecha <= rango[1]:
        celdas = [str(fecha.year), MESES_CLIMA_CORTOS[fecha.month - 1], str(fecha.day)]
        for v in visibles:
            if ctx.recorte_de(eid, fecha, v):
                celdas.append("S/D")
            else:
                celdas.append(ctx.texto(ctx.clima.dato(eid, fecha, v)))
        filas.append({"celdas": celdas})
        fecha += datetime.timedelta(days=1)
    return {"titulo": _con_estacion(declarado["titulo"], ctx, eid, rango[0], rango[1]),
            "subtitulo": declarado.get("subtitulo", ""), "pie": ctx.pie(),
            "nota": _nota_de_tabla(ctx, eid, visibles, rango),
            "columnas": columnas, "filas": filas}


def panel_lineas_temperatura(ctx, spec, eid, rango):
    """La linea de la temperatura media diaria (la de la maqueta). Los dias sin dato y los
    recortados van en null: la linea se CORTA, no une los extremos de un hueco."""
    import datetime
    declarado = spec["paneles"]["lineas-temperatura"]
    variable = ctx.decl["grafico"]
    titulo = _con_estacion(declarado["titulo"], ctx, eid, rango[0], rango[1])
    if variable not in ctx.clima.mide[eid]:
        return {"vacio": "Esta estación no mide la %s." % pr.minuscula_inicial(
            ctx.variable[variable]["etiqueta"]), "titulo": titulo}
    x, grupos, etiquetas, puntos, textos = [], [], [], [], []
    dias_del_mes = {}
    recortados = False
    fecha = rango[0]
    while fecha <= rango[1]:
        # Eje en dos niveles, como el de JC: el dia arriba (solo 1, 10 y 20, si no 365 rotulos
        # no se leen) y el mes abajo, una sola vez por mes ("jun-25").
        x.append(str(fecha.day) if fecha.day in (1, 10, 20) else "")
        grupos.append("%s-%s" % (MESES_CLIMA_CORTOS[fecha.month - 1], str(fecha.year)[2:]))
        dias_del_mes.setdefault(grupos[-1], 0)
        dias_del_mes[grupos[-1]] += 1
        etiquetas.append(_fecha_corta(fecha))
        valor = ctx.clima.dato(eid, fecha, variable)
        if valor is not None and ctx.recorte_de(eid, fecha, variable):
            valor, recortados = None, True
        puntos.append(None if valor is None
                      else float(pr.redondear(valor, ctx.decl["decimales"])))
        textos.append(ctx.texto(valor))
        fecha += datetime.timedelta(days=1)
    # Un mes con pocos dias en la punta (el 30 y 31 de mayo de arranque) no se rotula: su
    # rotulo se encimaria con el del mes siguiente.
    grupos = [g if dias_del_mes[g] >= 8 else "" for g in grupos]
    con_dato = [p for p in puntos if p is not None]
    if not con_dato:
        return {"vacio": "No hay datos de %s en el período que se puede publicar." %
                pr.minuscula_inicial(ctx.variable[variable]["etiqueta"]), "titulo": titulo}
    marcas = pr.marcas_eje(min(con_dato + [0.0]), max(con_dato + [0.0]))
    eje = {"min": marcas["min"], "max": marcas["max"], "paso": marcas["paso"],
           "etiquetas": {clave_js(m): pr.fmt_numero(m, 0) for m in marcas["marcas"]},
           "nombre": ctx.decl["eje_sin_unidad"] if not ctx.variable[variable].get("unidad")
           else ctx.variable[variable]["unidad"],
           "minimo": minimo_rotuladas()}
    nota = []
    if recortados:
        r = next(r for r in ctx.recortes
                 if r["estacion_id"] == eid and variable in r["variables"])
        nota.append("La línea se corta desde el %s: es un tramo que el control de calidad saca "
                    "de la pantalla (el motivo está en la nota de la tabla)."
                    % _fecha_corta(r["desde"]))
    if not ctx.variable[variable].get("unidad"):
        nota.append(ctx.decl["nota_sin_unidad"])
    return {"titulo": titulo, "subtitulo": declarado.get("subtitulo", ""), "pie": ctx.pie(),
            "nota": " ".join(nota), "x": x, "grupos": grupos, "x_rotar": 0,
            "etiquetas": etiquetas, "eje": eje, "puntos": puntos,
            "textos": textos, "color": ctx.colores.solido(variable)}


def construir_tablero_estaciones(ctx, spec):
    """La pagina "Estaciones agrometeorologicas INTA" (hoja "ClimEAI" de JC). Un combo por
    estacion, partido en un archivo por estacion: el navegador baja solo la que se mira."""
    tablero = tablero_base(ctx, spec, [filtro_estacion(ctx)])
    tablero["particion"] = "estacion"
    tarjeta = spec["tarjeta"]
    for eid in ctx.orden:
        meta = ctx.clima.estaciones[eid]
        contexto = {"nombre": titulo_literal(tarjeta["nombre"], estacion=meta["nombre"]),
                    "detalle": titulo_literal(
                        tarjeta["detalle"], inicio=_fecha_corta(meta["primer_dato"]),
                        fin=_fecha_corta(meta["ultimo_dato"])),
                    "icono": None}
        paneles = {"mapa-estaciones": panel_mapa_estaciones(ctx, spec, eid)}
        rango = ctx.rango(eid)
        leyenda = _leyenda_fuera(ctx, eid)
        if leyenda or not rango:
            # Fuera del ultimo anio (Sachayoj): figura en el mapa y en la lista, con su
            # leyenda, y los cuadros dicen por que no hay nada que mostrar.
            item = ctx.fuera.get(eid) or {}
            motivo = "%s %s: no se muestra en el último año. %s" % (
                meta["nombre"], leyenda or "sin datos en el último año",
                limpiar(item.get("motivo", "")))
            for id_panel in ("texto-definiciones", "tabla-diaria", "lineas-temperatura"):
                paneles[id_panel] = {"vacio": motivo.strip()}
        else:
            paneles["texto-definiciones"] = panel_definiciones(ctx, spec, eid)
            paneles["tabla-diaria"] = panel_tabla_diaria(ctx, spec, eid, rango)
            paneles["lineas-temperatura"] = panel_lineas_temperatura(ctx, spec, eid, rango)
        tablero["combos"][str(eid)] = {"contexto": contexto, "paneles": paneles}
    return tablero


def svg_de_estaciones(ctx):
    """La miniatura de la tarjeta "Red de Estaciones Agrometeorológicas": la silueta de la
    provincia con sus departamentos y un punto por estacion, dibujada con el GeoJSON de
    siempre y las coordenadas de la base 111. JC pega una captura de un mapa web; la nuestra
    sale de los datos y se actualiza sola. Colores del theme (cromo de marca, no dato)."""
    import math
    with open(os.path.join(DIR_CONFIGS, "dims", "sde-departamentos.geojson"), encoding="utf-8") as f:
        geo = json.load(f)
    (lon0, lon1), (lat0, lat1) = _extremos_geojson()
    escala_x = math.cos(math.radians((lat0 + lat1) / 2.0))
    alto = 300.0
    k = alto / (lat1 - lat0)
    ancho = (lon1 - lon0) * escala_x * k
    margen = 8.0

    def punto(lon, lat):
        return ("%.1f" % (margen + (lon - lon0) * escala_x * k),
                "%.1f" % (margen + (lat1 - lat) * k))

    caminos = []
    for feature in geo["features"]:
        geometria = feature["geometry"]
        poligonos = (geometria["coordinates"] if geometria["type"] == "MultiPolygon"
                     else [geometria["coordinates"]])
        trazo = []
        for poligono in poligonos:
            for anillo in poligono:
                trazo.append("M" + "L".join("%s,%s" % punto(x, y) for x, y in anillo) + "Z")
        caminos.append("".join(trazo))
    c = ctx.theme["colores"]
    puntos = []
    for e in ctx.orden:
        meta = ctx.clima.estaciones[e]
        cx, cy = punto(meta["longitud"], meta["latitud"])
        relleno = c["texto_apoyo"] if e in ctx.fuera else c["primario"]
        puntos.append('<circle cx="%s" cy="%s" r="6" fill="%s" stroke="%s" stroke-width="2"/>'
                      % (cx, cy, relleno, c["fondo_cuadro"]))
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %.0f %.0f" role="img">'
            '<path d="%s" fill="%s" stroke="%s" stroke-width="1"/>%s</svg>\n'
            % (ancho + 2 * margen, alto + 2 * margen, "".join(caminos), c["fondo_apoyo"],
               c["fondo_cuadro"], "".join(puntos)))


_FUENTES_POR_URL = None
_CAIDAS = None


def embebible(fuente_id):
    """Si el catalogo resolvio que ESA fuente se ve con el visor del organismo embebido (RF24.2).

    La decision no se toma aca: el catalogo la trae resuelta y con la medicion de que el
    organismo deja embeber su visor, y `fuentes_geo` corta la corrida si falta alguna de las
    dos cosas. Aca solo se consulta.
    """
    for fuente in fuentes_geo.cargar()["fuentes"]:
        if fuente.get("id") != fuente_id:
            continue
        mv = fuente.get("modo_visualizacion") or {}
        return mv.get("resuelto") == fuentes_geo.EMBEBIDO
    return False


def fuentes_caidas_hoy():
    """Los ids de fuente que hay que marcar como no disponibles (RF23.1).

    Son dos cosas sumadas: las que el catalogo DECLARA en `estado: caida` (lo escribe una
    persona) y las que el ultimo chequeo de vigencia OBSERVO caidas (`pipeline/vigencia_geo`).
    El build no le pide nada a ningun servidor: lee el archivo que dejo el chequeo. Si nunca se
    corrio, no hay ninguna caida y el sitio sale como siempre.
    """
    global _CAIDAS
    if _CAIDAS is None:
        declaradas = {f["id"] for f in fuentes_geo.cargar()["fuentes"]
                      if f.get("estado") == "caida"}
        _CAIDAS = declaradas | vigencia_geo.fuentes_caidas()
    return _CAIDAS




def fuente_geo_de(url):
    """El id de la fuente del catalogo que tiene esa URL, o None.

    Sirve para atar cada tarjeta que lleva al visor de un organismo con su ficha del catalogo
    de fuentes geoespaciales, sin que el spec tenga que repetir el id: la URL ya esta en los
    dos lados y tiene que ser la MISMA, que es justamente lo que conviene controlar.
    """
    global _FUENTES_POR_URL
    if _FUENTES_POR_URL is None:
        _FUENTES_POR_URL = {}
        for f in fuentes_geo.cargar()["fuentes"]:
            if f.get("url"):
                _FUENTES_POR_URL.setdefault(f["url"], f["id"])
    return _FUENTES_POR_URL.get(url)


def panel_accesos(ctx, spec, id_panel):
    """Un bloque de tarjetas de la portada ("Datos e informes" o "Mapas"). El destino de cada
    tarjeta es el id del spec de la pagina; la URL la resuelve `escribir_sitio`, que es quien
    sabe donde vive cada pagina (y corta si no existe)."""
    declarado = spec["paneles"][id_panel]
    tarjetas = []
    for item in declarado["tarjetas"]:
        tarjeta = {"organismo": item.get("organismo", ""), "titulo": item["titulo"],
                   "detalle": item.get("detalle", ""), "bajada": item.get("bajada", ""),
                   "destino": item.get("destino"), "miniatura": None,
                   "proximamente": item.get("proximamente", "")}
        # `externo`: la tarjeta lleva al VISOR DEL ORGANISMO, fuera del sitio (area "Mapas",
        # JC 15-nov-2026). Se abre en otra pestaña y no pasa por `url_de`, porque no es una
        # pagina nuestra. Es excluyente con `destino` y con `proximamente`.
        if item.get("externo"):
            if tarjeta["destino"] or tarjeta["proximamente"] or item.get("enlaces"):
                raise pr.ErrorDeProtocolo(
                    "La tarjeta %r de %s tiene `externo`: no puede tener tambien `destino`, "
                    "`proximamente` ni `enlaces`." % (item["titulo"], spec["id"]))
            # RF24 / RF1: lo que se publica sale de una fuente del catalogo. Si la URL de la
            # tarjeta no esta en `configs/fuentes-geoespaciales.yaml`, se esta enlazando algo
            # que nadie evaluo (licencia, condiciones de uso, vigencia), asi que corta.
            fuente_id = fuente_geo_de(item["externo"])
            if fuente_id is None:
                raise pr.ErrorDeProtocolo(
                    "La tarjeta %r de %s enlaza %s, que no esta en el catalogo de fuentes "
                    "geoespaciales. Toda fuente que se publica tiene que tener su ficha (con "
                    "su licencia y su estado) en configs/fuentes-geoespaciales.yaml."
                    % (item["titulo"], spec["id"], item["externo"]))
            tarjeta["fuente_geo"] = fuente_id
            # RF23.1: si la fuente esta caida -porque el catalogo lo declara o porque el ultimo
            # chequeo de vigencia no la encontro- la tarjeta lo dice. El enlace NO se saca: el
            # visitante tiene que poder intentarlo, y a lo mejor es el chequeo el que quedo
            # viejo. Lo que no se hace es dejarlo como si estuviera todo bien.
            if fuente_id in fuentes_caidas_hoy():
                # Texto PUBLICADO: va acentuado y en registro formal (regla de JC del
                # 16-oct-2026), y dice que es del ultimo control y no que este caido ahora.
                tarjeta["no_disponible"] = (
                    "El visor del organismo no respondía en el último control")
            if not str(item["externo"]).startswith("https://"):
                raise pr.ErrorDeProtocolo(
                    "La tarjeta %r de %s declara el externo %r: tiene que ser una URL https."
                    % (item["titulo"], spec["id"], item["externo"]))
            tarjeta["externo"] = item["externo"]
            # RF24.2: si el catalogo resolvio que esta fuente se ve con el visor del organismo
            # EMBEBIDO, la tarjeta lo abre adentro del sitio con el encuadre de RF22.4 en vez
            # de mandar al visitante a otra pestania. Solo las cinco que se midieron: los
            # visores del INTA y el de la ORA mandan X-Frame-Options y adentro de un iframe
            # saldrian en blanco, asi que esas siguen abriendo afuera (fuentes_geo.EMBEBIDO).
            if embebible(fuente_id):
                tarjeta["visor_embebido"] = True
        # Una tarjeta con VARIOS links (portada de Ganaderia, "Ganad Ingreso" de JC: cada especie
        # con la lista de sus paginas). La tarjeta no es un link; cada renglon lo es, y el que no
        # tiene pagina todavia va apagado con su "Próximamente".
        if item.get("enlaces"):
            if tarjeta["destino"] or tarjeta["proximamente"]:
                raise pr.ErrorDeProtocolo(
                    "La tarjeta %r de %s tiene `enlaces`: no puede tener tambien `destino` ni "
                    "`proximamente`." % (item["titulo"], spec["id"]))
            tarjeta["enlaces"] = []
            for enlace in item["enlaces"]:
                if bool(enlace.get("destino")) == bool(enlace.get("proximamente")):
                    raise pr.ErrorDeProtocolo(
                        "El enlace %r de la tarjeta %r de %s tiene que tener `destino` o "
                        "`proximamente` (una de las dos)."
                        % (enlace.get("texto"), item["titulo"], spec["id"]))
                tarjeta["enlaces"].append({"texto": enlace["texto"],
                                           "destino": enlace.get("destino"),
                                           "proximamente": enlace.get("proximamente", "")})
        elif not tarjeta.get("externo") and bool(tarjeta["destino"]) == bool(tarjeta["proximamente"]):
            raise pr.ErrorDeProtocolo(
                "La tarjeta %r de %s tiene que tener `destino`, `externo` o `proximamente` "
                "(una de las tres)." % (item["titulo"], spec["id"]))
        if item.get("miniatura") == "icono":
            # El icono de la especie del paquete de JC (site/assets/iconos/color/), el mismo que
            # lleva la tarjeta "Datos" de cada pagina de ganaderia.
            tarjeta["miniatura"] = ruta_icono("color", item["icono"])
            tarjeta["miniatura_icono"] = True
        elif item.get("miniatura") == "estaciones":
            tarjeta["miniatura"] = "%s/%s" % (PREFIJO, SVG_ESTACIONES)
        elif item.get("miniatura") == "imagen":
            # Una imagen fija de site/assets/ (la tapa de AgroMet en su tarjeta, Grupo 121 de
            # "Clima Ingreso"): la copia `imagenes_de_paneles`, que corta si no existe.
            tarjeta["miniatura"] = "%s/%s" % (PREFIJO, item["imagen"])
        elif item.get("miniatura") == "imagenes":
            # Varias fotos en cuadricula de 2x2 (las cuatro especies de la tarjeta "Ganaderia"
            # de "SID Ingreso"); tambien las copia `imagenes_de_paneles`.
            tarjeta["miniaturas"] = ["%s/%s" % (PREFIJO, r) for r in item["imagenes"]]
        elif item.get("miniatura") == "galeria":
            galeria = pr.cargar_yaml(os.path.join(DIR_MODELOS, item["destino"] + ".yaml"))
            galeria["slug_vista"] = item["destino"]
            mapas, destacado = mapas_clima(galeria)[:2]
            tarjeta["miniatura"] = mapas[destacado]["mini"]
        tarjetas.append(tarjeta)
    return {"titulo": declarado["titulo"], "subtitulo": declarado.get("subtitulo", ""),
            "pie": declarado["pie"], "tarjetas": tarjetas}


MESES_LARGOS_CLIMA = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
                      "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


def fecha_de_ejemplar(fecha):
    """La fecha de un ejemplar de AgroMet como la escribe JC: "7 octubre 2026" (pie de
    "Destacados" y rotulos de la pagina de informes)."""
    return "%d %s %d" % (fecha.day, MESES_LARGOS_CLIMA[fecha.month - 1], fecha.year)


def panel_destacados(spec, id_panel):
    """El bloque "Destacados" de la portada de AgroClima (`destacados-*`): la primera pagina del
    ultimo ejemplar de INTA AgroMet, tal cual la transcribe JC en su maqueta (W62 de "Clima
    Ingreso": "SE EXTRAE DE LA PRIMERA PÁGINA DEL ULTIMO EJEMPLAR DE AgroMet").

    Todo el contenido vive en el spec (ejemplar, figuras con su texto debajo, secciones de
    parrafos con el titulo en negrita) y se reemplaza con cada ejemplar; el build no compone
    texto, salvo el pie, que sale del `ejemplar` con la plantilla del spec para que el numero y
    la fecha citados no se desfasen del contenido. Las imagenes viven en site/assets/ y las
    copia `imagenes_de_paneles` como las de los cuadros `imagen-*`."""
    declarado = spec["paneles"][id_panel]
    if "ejemplar" not in declarado:
        # Sin ejemplar de otro organismo (los "Destacados" de la portada de Ganaderia, que son
        # anillos armados con los marts): el pie es literal del spec y los bloques los agrega
        # el constructor de esa portada (`bloques_de_destacados`).
        return {"titulo": declarado["titulo"], "subtitulo": declarado.get("subtitulo", ""),
                "pie": declarado["pie"], "pie_rotulo": "", "figuras": [], "secciones": []}
    ejemplar = declarado["ejemplar"]
    fecha = ejemplar["fecha"]
    if not isinstance(fecha, datetime.date):
        raise pr.ErrorDeProtocolo("`%s.ejemplar.fecha` de %s tiene que ser una fecha AAAA-MM-DD."
                                  % (id_panel, spec["id"]))
    fecha_texto = fecha_de_ejemplar(fecha)
    pie = declarado["pie"].format(publicacion=ejemplar["publicacion"], numero=ejemplar["numero"],
                                  fecha=fecha_texto)
    figuras = []
    for figura in declarado["figuras"]:
        ruta = os.path.join(DIR_ASSETS, figura["imagen"])
        if not os.path.exists(ruta):
            raise pr.ErrorDeProtocolo("El bloque %s de %s pide site/assets/%s, que no existe."
                                      % (id_panel, spec["id"], figura["imagen"]))
        ancho, alto = _dimensiones_imagen(ruta)
        figuras.append({"imagen": "%s/%s" % (PREFIJO, figura["imagen"]), "alt": figura["alt"],
                        "ancho": ancho, "alto": alto, "texto": limpiar(figura["texto"])})
    secciones = [{"titulo": s["titulo"],
                  "parrafos": [{"titulo": p["titulo"], "texto": limpiar(p["texto"])}
                               for p in s["parrafos"]]}
                 for s in declarado.get("secciones") or []]
    rotulo = declarado.get("pie_rotulo", "")
    return {"titulo": declarado["titulo"], "subtitulo": declarado.get("subtitulo", ""),
            "pie": ("%s: %s" % (rotulo, pie)) if rotulo else pie, "pie_rotulo": rotulo,
            "figuras": figuras, "secciones": secciones}


def construir_tablero_agroclima(ctx, spec):
    """La portada de la rama ("Clima Ingreso" de JC): dos bloques de tarjetas y, a la derecha,
    los "Destacados" del ultimo AgroMet. Sin filtros."""
    tablero = tablero_base(ctx, spec, [])
    tablero["combos"][""] = {"paneles": {
        id_panel: (panel_destacados(spec, id_panel) if id_panel.startswith("destacados-")
                   else panel_accesos(ctx, spec, id_panel))
        for id_panel in (p["id"] for p in spec["paneles"]["orden"])}}
    tablero["archivos_extra"] = {"public/plataforma/" + SVG_ESTACIONES: svg_de_estaciones(ctx)}
    return tablero


def construir_tablero_mapas_ingreso(ctx, spec):
    """La portada del area "Mapas" (JC, 15-nov-2026: "con el mismo formato de 'Agroclima'").

    Son solo bloques de tarjetas: cuatro `accesos-*`, uno por organismo. A diferencia de la
    portada de AgroClima no hay "Destacados" ni miniatura calculada -las miniaturas son las
    capturas del propio JC, fijas en site/assets/mapas/ingreso/- asi que tampoco necesita el
    SVG de las estaciones.
    """
    tablero = tablero_base(ctx, spec, [])
    tablero["combos"][""] = {"paneles": {
        id_panel: panel_accesos(ctx, spec, id_panel)
        for id_panel in (p["id"] for p in spec["paneles"]["orden"])}}
    return tablero


# ==========================================================================
# Ganaderia · portada de la rama ("Ganad Ingreso", 15-oct-2026)
# ==========================================================================
class ContextoGanaderiaIngreso:
    """La portada de Ganaderia: tarjetas por especie (forma `accesos-*`) y "Destacados" con seis
    anillos de participacion por especie y por hacienda mayor/menor. No tiene base propia: lee
    el stock de cada especie de los MISMOS marts que sus paginas
    (`_comunes-ganaderia-ingreso.yaml`)."""

    familia = "ganaderia-ingreso"

    def __init__(self, con):
        self.protocolo = pr.cargar_protocolo()
        self.comunes = pr.cargar_comunes(self.familia)
        self.theme = pr.cargar_theme()
        self.navegacion = pr.cargar_yaml(os.path.join(DIR_SITE, "navegacion.yaml"))
        self.colores = pr.Colores(self.protocolo, self.comunes, self.theme)
        self.especies, self.nombre_especie = {}, {}
        self.por_depto = {}
        self.fuentes = set()
        anios_por_especie = []
        for decl in self.comunes["especies"]:
            if decl.get("marts_de"):
                comunes_especie = pr.cargar_comunes(decl["marts_de"])
                marts = comunes_especie["marts"]
                agregado = comunes_especie["categorias"]["agregado"]
            else:
                marts, agregado = decl["marts"], "Total"
            datos = stk.StockEspecie(con, marts, agregado)
            self.fuentes.update(datos.fuentes)
            up = decl["up"]
            if up["de"] not in ("serie", "estratos"):
                raise pr.ErrorDeProtocolo("`up.de` de %s tiene que ser serie o estratos."
                                          % decl["id"])
            valores = {}
            for anio in datos.anios:
                cabezas = datos.anual.get((anio, agregado, "cabezas"))
                if up["de"] == "serie":
                    unidades = datos.anual.get((anio, agregado, up["medida"]))
                else:
                    unidades = datos.total_estratos_provincia(anio, up["medida"])
                if cabezas is not None and unidades is not None:
                    valores[anio] = {"cabezas": cabezas, "up": unidades}
            # Lo mismo por DEPARTAMENTO (el SID, hoja "SID Muestra Dto-Dto 2": "Hay que generar
            # estos graficos para el departamento"). Sale de los mismos marts y con la misma
            # regla de UP que la provincia.
            por_depto = {}
            for (anio, geo, categoria, medida), valor in datos.depto.items():
                if categoria != agregado or medida != "cabezas":
                    continue
                if up["de"] == "serie":
                    unidades = datos.depto.get((anio, geo, agregado, up["medida"]))
                else:
                    unidades = datos.total_estratos_depto(anio, geo, up["medida"])
                por_depto[(anio, geo)] = {"cabezas": valor, "up": unidades}
            self.por_depto[decl["id"]] = por_depto
            if not valores:
                raise pr.ErrorDeProtocolo("La especie %s no tiene ningun anio con cabezas y UP."
                                          % decl["id"])
            self.especies[decl["id"]] = valores
            self.nombre_especie[decl["id"]] = decl["nombre"]
            anios_por_especie.append(set(valores))
        comunes_anios = set.intersection(*anios_por_especie)
        if not comunes_anios:
            raise pr.ErrorDeProtocolo("Las especies de la portada de Ganaderia no comparten "
                                      "ningun anio con cabezas y UP.")
        # El ultimo anio con dato de TODAS: un anillo con anios mezclados no es participacion.
        self.anio = max(comunes_anios)

    def valor_depto(self, especie, medida, geo, anio=None):
        """Las cabezas o UP de una especie en un departamento, en el anio de la portada. Una
        especie sin fila en ese departamento es None (no informo), no cero."""
        if especie not in self.por_depto:
            raise pr.ErrorDeProtocolo("Un cuadro del SID nombra la especie %r, que no esta en "
                                      "_comunes-ganaderia-ingreso." % especie)
        fila = self.por_depto[especie].get((anio or self.anio, geo))
        return fila.get(medida) if fila else None

    def valor(self, especie, medida):
        if especie not in self.especies:
            raise pr.ErrorDeProtocolo("Un anillo de la portada de Ganaderia nombra la especie "
                                      "%r, que no esta en _comunes-ganaderia-ingreso." % especie)
        return self.especies[especie][self.anio][medida]


UNIDAD_DE_HACIENDA = {"cabezas": "cabezas", "up": "UP"}


def bloques_de_destacados(ctx, declarado):
    """Los bloques de los "Destacados" de la portada de Ganaderia, en el orden de JC: filas de
    dos anillos y renglones de texto entre ellas (su AM17). Cada porcion SUMA las especies que
    declara el spec ("Hacienda mayor" = bovinos + bubalinos + equinos); el porcentaje es sobre
    el total del anillo. Los colores van por POSICION en la paleta del theme, como en su Excel
    (la primera porcion de cada anillo en el primer color), sin repetirse dentro de un anillo."""
    bloques = []
    for bloque in declarado["bloques"]:
        if "texto" in bloque:
            bloques.append({"texto": limpiar(bloque["texto"])})
            continue
        anillos = []
        for anillo in bloque["anillos"]:
            medida = anillo["medida"]
            if medida not in UNIDAD_DE_HACIENDA:
                raise pr.ErrorDeProtocolo("La medida de un anillo de Destacados tiene que ser "
                                          "cabezas o up (dice %r)." % medida)
            partes = [(p["nombre"], sum(ctx.valor(e, medida) for e in p["especies"]))
                      for p in anillo["porciones"]]
            total = sum(v for _, v in partes)
            colores = ctx.colores.por_categoria([n for n, _ in partes], respetar_orden=True)
            porciones = []
            for nombre, valor in partes:
                pct = pr.fmt_pct(valor / total * 100, 2)
                porciones.append({"n": nombre, "v": valor, "pct": pct,
                                  "t": "%s %s" % (pr.fmt_numero(valor, 0),
                                                  UNIDAD_DE_HACIENDA[medida]),
                                  "color": colores[nombre]})
            anillos.append({"titulo": anillo["titulo"].format(anio=ctx.anio),
                            "porciones": porciones})
        bloques.append({"anillos": anillos})
    return bloques


def construir_tablero_ganaderia_ingreso(ctx, spec):
    """La portada de la rama Ganaderia ("Ganad Ingreso" de JC): a la izquierda las tarjetas por
    especie con los links a sus paginas y a la derecha "Destacados", con los anillos de la
    hacienda mayor y menor. Sin filtros. Mismo patron que la portada de AgroClima."""
    tablero = tablero_base(ctx, spec, [])
    paneles = {}
    for id_panel in (p["id"] for p in spec["paneles"]["orden"]):
        if id_panel.startswith("destacados-"):
            panel = panel_destacados(spec, id_panel)
            declarado = spec["paneles"][id_panel]
            panel["bloques"] = bloques_de_destacados(ctx, declarado)
            panel["pie"] = declarado["pie"].format(
                organismos=" - ".join(sorted(ctx.fuentes, key=pr.clave_alfabetica)))
            paneles[id_panel] = panel
        else:
            paneles[id_panel] = panel_accesos(ctx, spec, id_panel)
    tablero["combos"][""] = {"paneles": paneles}
    return tablero


# ==========================================================================
# SID · Sistema de Informacion Departamental (maqueta "0000000000 Maqueta SID 1.xlsx",
# 20-oct-2026; lectura en docs/maqueta-sid.md)
# ==========================================================================
# Un cuadro que NO va en la seleccion vigente: la misma pagina del SID dibuja la hoja "SID
# Muestra Dto-1" (todos los cultivos) o la "SID Muestra Dto-xCultivo" (un cultivo), que no
# tienen los mismos cuadros. El navegador lo esconde (`oculto`); `vacio` es solo para que
# `verificar_tablero` no le pida pie de fuente a un cuadro que no se dibuja.
OCULTO = {"titulo": "", "oculto": True, "vacio": "no corresponde a esta seleccion"}

# Los cuadros de cada una de las dos hojas de agricultura del SID.
SID_AGRI_TODOS = ("mapa", "anillo--todos", "tendencia--todos", "apiladas--verano-tn",
                  "apiladas--verano-pct", "apiladas--invierno-tn", "apiladas--invierno-pct")
SID_AGRI_CULTIVO = ("top", "tabla-datos", "tendencia", "anillo", "combo--prod-rend")
SID_CARTERA = (("verano", False, "apiladas--verano-tn"), ("verano", True, "apiladas--verano-pct"),
               ("invierno", False, "apiladas--invierno-tn"),
               ("invierno", True, "apiladas--invierno-pct"))


class ContextoSid:
    """El SID no tiene base propia: junta la agricultura de la base 9 (sus hojas de cultivos) y
    el stock de ganaderia de los marts de cada especie (la hoja de "Todas las especies"), que
    son exactamente los datos que JC pone en su maqueta."""

    familia = "sid"

    def __init__(self, agri, ganaderia):
        self.agri = agri
        self.ganaderia = ganaderia
        self.comunes = pr.cargar_comunes(self.familia)
        self.protocolo = agri.protocolo
        self.theme = agri.theme
        self.navegacion = agri.navegacion
        self.colores = agri.colores
        self.departamentos = departamentos_sid(self.comunes)

    def nombre(self, geo):
        """El nombre del departamento como lo escriben los cuadros (el canonico de dim_geo)."""
        return self.agri.hechos.nombre.get(geo) or nombres_extra_geojson()[geo]


def _clave_depto(nombre):
    return re.sub(r"[^A-Z]", "", sin_tildes_mayuscula(nombre))


def departamentos_sid(comunes):
    """Los departamentos del menu del SID, en el orden y con el nombre que les da JC (columna B
    de sus cinco hojas: "Gral Taboada", "La Banda", "Río Hondo"), con su geo_id. Se buscan por
    nombre en el GeoJSON de la provincia; uno que no se encuentre, o uno del GeoJSON que falte
    en la lista, corta la corrida: el menu tiene que nombrar a los 27."""
    geo = nombres_extra_geojson()
    por_clave = {_clave_depto(n): g for g, n in geo.items()}
    alias = comunes["departamentos"].get("alias") or {}
    salida = []
    for nombre in comunes["departamentos"]["nombres"]:
        candidatos = [_clave_depto(nombre)] + [_clave_depto(a) for a in alias.get(nombre, [])]
        encontrado = next((por_clave[c] for c in candidatos if c in por_clave), None)
        if encontrado is None:
            raise pr.ErrorDeProtocolo(
                "El departamento %r del SID (_comunes-sid.yaml) no esta en el GeoJSON de la "
                "provincia. Declarar su nombre en `departamentos.alias`." % nombre)
        salida.append((encontrado, nombre))
    faltan = sorted(set(geo) - {g for g, _ in salida})
    if faltan:
        raise pr.ErrorDeProtocolo("Al menu del SID le faltan departamentos: %s"
                                  % ", ".join(geo[g] for g in faltan))
    return salida


def panel_mapa_ubicacion(ctx, declarado, pie, selecciona=False, ficha=None):
    """El mapa de UBICACION del SID: la provincia con todos los departamentos del mismo color.
    Con un departamento elegido el navegador atenua los demas y deja solo su nombre, que es el
    dibujo de JC (el departamento en negro sobre la provincia en blanco). Es el selector: en la
    portada el clic abre el departamento (`ficha`) y adentro lo cambia en el acto
    (`selecciona`)."""
    deptos = [{"id": g, "nombre": ctx.nombre(g), "v": 1, "t": "", "filas": [],
               "color": declarado["color"]} for g, _ in ctx.departamentos]
    return {
        "titulo": declarado.get("titulo", ""),
        "subtitulo": "",
        "pie": pie,
        "geojson": GEOJSON,
        "accion": declarado.get("rotulo_accion"),
        "rotulos": bool(declarado.get("rotulos_departamento")),
        "accion_con_departamento": declarado.get("rotulo_cambiar"),
        "selecciona": selecciona,
        "ficha": ficha,
        "aspecto": aspecto_mapa(), "relacion": relacion_mapa(),
        "deptos": deptos,
        "unidad": "",
        "escala": {"unidad": "", "tramos": []},
        "total": "",
    }


def url_de_pagina_sid(ctx, spec_id, consulta=""):
    """La URL de una pagina del SID por el id de su spec (`pagina` de su seccion)."""
    spec = pr.cargar_yaml(os.path.join(DIR_MODELOS, spec_id + ".yaml"))
    seccion = next(x for x in ctx.navegacion["secciones"] if x["id"] == spec["seccion"])
    pagina = spec.get("pagina")
    return "%s/%s%s%s" % (PREFIJO, seccion["url"], "/" + pagina if pagina else "", consulta)


def _ranking_sid(declarado, valores, total, unidad, pie, texto):
    """Una tabla de ranking por departamento de la portada del SID: puesto, departamento, valor
    y % sobre el total provincial, de mayor a menor. `valores` es [(geo, nombre, valor)]."""
    filas = [(g, n, v) for g, n, v in valores if v]
    ordenados = ordenar_desc(filas)
    puesto_de = puestos([(g, v) for g, _, v in ordenados])
    return {
        "titulo": declarado["titulo"],
        "subtitulo": declarado.get("subtitulo", ""),
        "pie": pie,
        "columnas": [{"etiqueta": "Puesto", "num": False},
                     {"etiqueta": "Departamento", "num": False},
                     {"etiqueta": declarado["columna"], "num": True},
                     {"etiqueta": "% sobre Total prov.", "num": True}],
        "filas": [{"geo": g, "celdas": ["%d°" % puesto_de[g], n, texto(v),
                                        participacion_texto(v, total)]}
                  for g, n, v in ordenados],
    }


def _fuente_ganaderia_sid(gan):
    """La cita de los cuadros de stock del SID: los organismos de los marts de las especies,
    como en la portada de Ganaderia."""
    return "Fuente: %s" % " - ".join(sorted(gan.fuentes, key=pr.clave_alfabetica))


def construir_tablero_sid(ctx, spec):
    """La portada del SID (hoja "SID Ingreso"): que es el SID, que informacion contiene, el mapa
    para elegir el departamento y los RANKINGS POR DEPARTAMENTO que JC pide en la H73 ("FALTA
    AGREGAR RANKING DE PRODUCCION DE TODOS LOS CULTIVOS Y DE TODAS LAS CABEZAS (GENERAL, GANADO
    MAYOR Y MENOR)"). Sin filtros."""
    agri, gan = ctx.agri, ctx.ganaderia
    tablero = tablero_base(ctx, spec, [])
    paneles = {}
    for item in spec["paneles"]["orden"]:
        id_panel = item["id"]
        declarado = spec["paneles"][id_panel]
        if id_panel.startswith("texto-"):
            paneles[id_panel] = panel_texto(spec, id_panel)
        elif id_panel.startswith("accesos-"):
            paneles[id_panel] = panel_accesos(ctx, spec, id_panel)
        elif id_panel == "mapa--ubicacion":
            paneles[id_panel] = panel_mapa_ubicacion(
                ctx, declarado, declarado["fuente"],
                ficha=url_de_pagina_sid(ctx, declarado["lleva_a"], "?departamento="))
        elif id_panel.startswith("top--"):
            if declarado["de"] == "produccion":
                campania = agri.campania_defecto
                cultivos = cultivos_con_datos(agri)
                valores = [(g, ctx.nombre(g),
                            medida_provincial(agri, campania, cultivos, "produccion_tn", [g]))
                           for g, _ in ctx.departamentos]
                total = medida_provincial(agri, campania, cultivos, "produccion_tn")
                panel = _ranking_sid(
                    declarado, valores, total, "tn", agri.pie(spec),
                    lambda v: agri.precision.texto(v, "produccion_tn", "departamento"))
                panel["titulo"] = titulo_literal(panel["titulo"], campania=campania)
            else:
                especies = declarado["especies"]
                valores = []
                for g, _ in ctx.departamentos:
                    partes = [gan.valor_depto(e, "cabezas", g) for e in especies]
                    valores.append((g, ctx.nombre(g),
                                    sum(p for p in partes if p) if any(partes) else None))
                total = sum(gan.valor(e, "cabezas") for e in especies)
                panel = _ranking_sid(declarado, valores, total, "cabezas",
                                     _fuente_ganaderia_sid(gan),
                                     lambda v: pr.fmt_numero(v, 0))
                panel["titulo"] = titulo_literal(panel["titulo"], anio=str(gan.anio))
            paneles[id_panel] = panel
        else:
            raise pr.ErrorDeProtocolo("El tablero %s no sabe armar el cuadro %s"
                                      % (spec["id"], id_panel))
    tablero["combos"][""] = {"paneles": paneles}
    tablero["departamentos_menu"] = ctx.departamentos
    return tablero


def construir_tablero_sid_agricultura(ctx, spec):
    """Agricultura de UN departamento en el SID. Es una sola pagina con las dos hojas de JC:
    "SID Muestra Dto-1" con el cultivo en "Todos" (por defecto: "POR DEFECTO SE MUESTRA LA
    OPCION TODOS LOS CULTIVOS") y "SID Muestra Dto-xCultivo" con un cultivo elegido. El cultivo
    se elige con los mismos chips que Agricultura ("EXACTAMENTE IGUAL QUE EN AGRI") y solo los
    que el departamento tiene ("ESTA PERFECTO ESTO QUE SOLO SEA POSIBLE SELECCIONAR CULTIVOS DE
    ESE DTO"). Los cuadros que no van en la hoja vigente se esconden (`OCULTO`).

    Lo provincial (el mapa de calor de produccion y el ranking) va en el combo; lo del
    departamento va en la capa departamental, un archivo por departamento, igual que el clic
    del mapa de cultivos extensivos. La cartera de cultivos de verano e invierno no depende del
    cultivo ni de la campaña: viaja una vez por departamento (`comunes`)."""
    agri = ctx.agri
    hechos = agri.hechos
    cultivos = cultivos_visibles(agri)
    etiquetas = {c: hechos.cultivo_para_titulo(c) for c in cultivos}
    etiquetas[TODOS] = "Todos"
    opciones_cultivo = con_iconos_de_cultivo(agri, opciones(cultivos + [TODOS], etiquetas))
    opciones_cultivo[-1]["grande"] = True
    tablero = tablero_base(ctx, spec, [
        {"id": "cultivo", "etiqueta": "Cultivo", "zona": "selector",
         "opciones": opciones_cultivo, "defecto": TODOS},
        filtro_campania(agri),
    ])
    # Partido por cultivo, como cultivos extensivos: el navegador baja el del cultivo elegido.
    tablero["particion"] = "cultivo"
    pie = agri.pie(spec)
    ubicacion = panel_mapa_ubicacion(ctx, spec["paneles"]["mapa--ubicacion"], pie,
                                     selecciona=True)
    for cultivo in cultivos + [TODOS]:
        todos = cultivo == TODOS
        lista = cultivos_del_filtro(agri, cultivo)
        nombre_contexto = "Todos los cultivos" if todos else etiquetas[cultivo]
        for campania in agri.ventana:
            paneles = {"mapa--ubicacion": ubicacion}
            if todos:
                paneles["mapa"] = panel_mapa_cultivos(agri, spec, campania, lista,
                                                      "produccion_tn", pie, True)
                paneles["top"] = OCULTO
            else:
                paneles["mapa"] = OCULTO
                paneles["top"] = panel_top_cultivos(agri, spec, campania, lista, False, pie,
                                                    nombre_contexto)
            tablero["combos"]["|".join([cultivo, campania])] = {"paneles": paneles}
    capa = {}
    for geo, _ in ctx.departamentos:
        nombre = ctx.nombre(geo)
        comunes = {id_panel: _info_cartera(agri, spec, geo, estacion, pct, pie)
                   for estacion, pct, id_panel in SID_CARTERA}
        combos, claves = {}, []
        for cultivo in cultivos + [TODOS]:
            todos = cultivo == TODOS
            lista = cultivos_del_filtro(agri, cultivo)
            nombre_contexto = "Todos los cultivos" if todos else etiquetas[cultivo]
            prod_rend = None if todos else _info_prod_rendimiento(agri, spec, geo, cultivo, pie)
            for campania in agri.ventana:
                tendencia = panel_tendencia_cosecha_produccion(
                    agri, spec, campania, lista, todos, pie, nombre_contexto, [geo], nombre)
                anillo = panel_anillo_participacion(agri, spec, campania, pie, [geo], nombre)
                if todos:
                    p = {"anillo--todos": anillo, "tendencia--todos": tendencia}
                    p.update({i: OCULTO for i in ("tabla-datos", "tendencia", "anillo",
                                                  "combo--prod-rend")})
                else:
                    p = {"tendencia": tendencia, "anillo": anillo,
                         "tabla-datos": panel_tabla_datos_cultivos(
                             agri, spec, campania, lista, False, pie, [geo],
                             cultivo_titulo=nombre_contexto, area=nombre),
                         "combo--prod-rend": prod_rend}
                    p.update({i: OCULTO for i in SID_AGRI_TODOS if i != "mapa"})
                clave = "|".join([cultivo, campania])
                combos[clave] = {"paneles": p}
                if not tendencia.get("vacio"):
                    claves.append(clave)
        capa[geo] = {"nombre": nombre, "combos": combos, "comunes": comunes,
                     "claves": sorted(claves)}
    tablero["capa_departamental"] = capa
    tablero["departamento_obligatorio"] = ctx.departamentos[0][0]
    tablero["departamentos_menu"] = ctx.departamentos
    return tablero


def panel_anillo_hacienda_sid(ctx, declarado, geo, pie):
    """Un anillo de la hoja "SID Muestra Dto-Dto 2": la hacienda mayor y menor, o las especies
    de cada una, en cabezas o en UP, DEL DEPARTAMENTO. Son los seis de la portada de Ganaderia
    recortados ("Hay que generar estos graficos para el departamento. Yo puse de ejemplo los de
    la provincia"). Una especie sin registro en el departamento no suma (no es lo mismo que
    cero, y la nota lo dice)."""
    gan = ctx.ganaderia
    medida = declarado["medida"]
    titulo = declarado["titulo"].format(anio=gan.anio, departamento=ctx.nombre(geo))
    partes = []
    for p in declarado["porciones"]:
        valores = [gan.valor_depto(e, medida, geo) for e in p["especies"]]
        partes.append((p["nombre"], sum(v for v in valores if v) if any(valores) else 0))
    total = sum(v for _, v in partes)
    if not total:
        return panel_vacio(titulo, "El departamento no registra existencias de estas especies "
                                   "en %d." % gan.anio)
    colores = gan.colores.por_categoria([n for n, _ in partes], respetar_orden=True)
    return {
        "titulo": titulo,
        "subtitulo": "En %s" % UNIDAD_DE_HACIENDA[medida],
        "pie": pie,
        "porciones": [{"n": n, "v": v, "pct": pr.fmt_pct(v / total * 100, 2),
                       "t": "%s %s" % (pr.fmt_numero(v, 0), UNIDAD_DE_HACIENDA[medida]),
                       "color": colores[n]} for n, v in partes if v],
    }


def construir_tablero_sid_ganaderia(ctx, spec):
    """Ganaderia de UN departamento en el SID, "Todas las especies" (hoja "SID Muestra Dto-Dto
    2"): el mapa de ubicacion, las especies con sus paginas (las mismas de Ganaderia, ya en el
    departamento: "EN ESENCIA ES LO MISMO QUE SE VE EN GANADERIA PERO TRASLADADA A ESTA AREA DEL
    SID") y los seis anillos de participacion del departamento. Sin filtros: el anio es el de
    la portada de Ganaderia, el ultimo con dato de todas las especies."""
    tablero = tablero_base(ctx, spec, [])
    pie_anillos = _fuente_ganaderia_sid(ctx.ganaderia)
    paneles = {"mapa--ubicacion": panel_mapa_ubicacion(
        ctx, spec["paneles"]["mapa--ubicacion"], spec["paneles"]["mapa--ubicacion"]["fuente"],
        selecciona=True)}
    ids_anillos = [p["id"] for p in spec["paneles"]["orden"] if p["id"].startswith("anillo--")]
    for item in spec["paneles"]["orden"]:
        if item["id"].startswith("accesos-"):
            paneles[item["id"]] = panel_accesos(ctx, spec, item["id"])
            # Los links llevan el departamento elegido (lo agrega el navegador).
            paneles[item["id"]]["con_departamento"] = True
    tablero["combos"][""] = {"paneles": paneles}
    capa = {}
    for geo, _ in ctx.departamentos:
        p = {i: panel_anillo_hacienda_sid(ctx, spec["paneles"][i], geo, pie_anillos)
             for i in ids_anillos}
        capa[geo] = {"nombre": ctx.nombre(geo), "combos": {"": {"paneles": p}},
                     "claves": [""]}
    tablero["capa_departamental"] = capa
    tablero["departamento_obligatorio"] = ctx.departamentos[0][0]
    tablero["departamentos_menu"] = ctx.departamentos
    return tablero


def _dimensiones_imagen(ruta):
    """(ancho, alto) de un JPEG, un GIF o un PNG, leyendo su cabecera. Lo usa la grilla para
    reservar la caja de cada miniatura ANTES de que baje (ver `.galeria-mapa img`): los mapas
    de clima son verticales y no tienen la proporcion de los forrajeros. Tambien las imagenes
    de "Destacados" de la portada de AgroClima."""
    import struct
    with open(ruta, "rb") as f:
        datos = f.read()
    # PNG (las imagenes de "Destacados"): ancho y alto en el IHDR, el primer chunk.
    if datos[:8] == b"\x89PNG\r\n\x1a\n" and datos[12:16] == b"IHDR":
        return struct.unpack(">II", datos[16:24])
    if datos[:6] in (b"GIF87a", b"GIF89a"):
        return struct.unpack("<HH", datos[6:10])
    if datos[:2] == b"\xff\xd8":
        i = 2
        while i < len(datos) - 9:
            if datos[i] != 0xFF:
                i += 1
                continue
            marca = datos[i + 1]
            if marca in (0xD8, 0x01) or 0xD0 <= marca <= 0xD7:
                i += 2
                continue
            largo = struct.unpack(">H", datos[i + 2:i + 4])[0]
            if marca in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD,
                         0xCE, 0xCF):
                alto, ancho = struct.unpack(">HH", datos[i + 5:i + 9])
                return ancho, alto
            i += 2 + largo
    raise pr.ErrorDeProtocolo("No se pudo leer el tamaño de la imagen %s (solo JPEG, GIF o PNG)."
                              % ruta)


def periodo_de_mapa_clima(spec, grupo):
    """(desde, hasta, rotulo) de un mapa, CALCULADO del nombre de su archivo. Es lo que pide JC
    ("CORRECTAS LAS FECHAS Y LAS MINIATURAS"): los rotulos de su maqueta son aproximados.

      decada            et_202609_3 -> "21 al 30 septiembre" (decada 1: 1 al 10; 2: 11 al 20;
                        3: 21 al ultimo dia del mes, la definicion del producto)
      decada-variacion  db_202609_1 -> "1 vs. 10 septiembre" (formato de JC: 1 vs. 10,
                        10 vs. 20, 20 vs. 30/31)
      decada-al         pj_202609_3 -> "al 30 septiembre"
      dias-julianos     iv_2026241 (16 dias) -> "29 agosto al 13 septiembre"; el dia DDD es el
                        primero del periodo y el ultimo se corta el 31/12
      fecha             G1_20261004 (ORA) -> "4 octubre 2026"
    """
    import calendar
    import datetime
    regla = spec["periodo"]
    mes_largo = MESES_FORRAJE_LARGOS
    if regla in ("decada", "decada-variacion", "decada-al"):
        anio, mes, decada = int(grupo["anio"]), int(grupo["mes"]), int(grupo["decada"])
        ultimo = calendar.monthrange(anio, mes)[1]
        desde = datetime.date(anio, mes, 1 + 10 * (decada - 1))
        hasta = datetime.date(anio, mes, ultimo if decada == 3 else 10 * decada)
        nombre_mes = mes_largo[mes - 1]
        if regla == "decada":
            rotulo = "%d al %d %s" % (desde.day, hasta.day, nombre_mes)
        elif regla == "decada-variacion":
            inicio = {1: 1, 2: 10, 3: 20}[decada]
            rotulo = "%d vs. %d %s" % (inicio, hasta.day, nombre_mes)
        else:
            rotulo = "al %d %s" % (hasta.day, nombre_mes)
        return desde, hasta, rotulo
    if regla == "dias-julianos":
        anio, dia = int(grupo["anio"]), int(grupo["dia"])
        primero = datetime.date(anio, 1, 1)
        fin_anio = datetime.date(anio, 12, 31)
        if not 1 <= dia <= (fin_anio - primero).days + 1:
            raise pr.ErrorDeProtocolo("Dia juliano %d fuera del anio %d en %s"
                                      % (dia, anio, spec["slug_vista"]))
        desde = primero + datetime.timedelta(days=dia - 1)
        hasta = min(desde + datetime.timedelta(days=spec["dias"] - 1), fin_anio)
        if desde.month == hasta.month:
            rotulo = "%d al %d %s" % (desde.day, hasta.day, mes_largo[hasta.month - 1])
        else:
            rotulo = "%d %s al %d %s" % (desde.day, mes_largo[desde.month - 1],
                                         hasta.day, mes_largo[hasta.month - 1])
        return desde, hasta, rotulo
    if regla == "fecha":
        texto = grupo["fecha"]
        fecha = datetime.date(int(texto[:4]), int(texto[4:6]), int(texto[6:]))
        return fecha, fecha, "%d %s %d" % (fecha.day, mes_largo[fecha.month - 1], fecha.year)
    if regla == "campania":
        # El Mapa Nacional de Cultivos (JC, 15-nov-2026). No hay nada que CALCULAR del nombre
        # del archivo: el periodo de cada mitad de la campania lo escribe el informe del INTA y
        # el spec lo transcribe en `tramos` (`mnc_ver25` -> el tramo "ver"). Deducir un rango de
        # fechas de "ver25" seria inventarlo.
        tramo = (spec.get("tramos") or {}).get(grupo["tramo"])
        if not tramo:
            raise pr.ErrorDeProtocolo(
                "%s: el mapa trae el tramo de campania %r y `tramos` del spec no lo declara. "
                "Cada tramo lleva desde, hasta y rotulo, copiados del informe de la fuente."
                % (spec["slug_vista"], grupo["tramo"]))
        if set(tramo) != {"desde", "hasta", "rotulo"}:
            raise pr.ErrorDeProtocolo("%s: cada tramo de `tramos` lleva desde, hasta y rotulo."
                                      % spec["slug_vista"])
        return tramo["desde"], tramo["hasta"], tramo["rotulo"]
    raise pr.ErrorDeProtocolo("%s declara `periodo: %s`, que el build no sabe rotular."
                              % (spec["slug_vista"], regla))


def mapas_clima(spec):
    """(mapas, destacado, filas, columnas, archivos, anios) de una galeria de AgroClima.

    Lee la CARPETA (no una lista escrita a mano) y aplica la VENTANA del spec: el mapa nuevo
    aparece solo y el mas viejo sale solo, sin que la galeria crezca. Un archivo cuyo nombre no
    siga el patron, un mapa sin su miniatura (o al reves), un cultivo de la ORA sin nombre en el
    spec o dos archivos para el mismo mapa CORTAN el build: un mapa no se pierde ni se duplica
    en silencio.

      mapas      en el orden de la grilla (el mas reciente primero), cada uno con su rotulo,
                 su titulo para el popup y el tamaño de su miniatura
      destacado  indice del mapa grande de arriba a la izquierda (el mas reciente)
      filas      solo la ORA: [{titulo, celdas: [indice o None por cultivo]}]
      columnas   solo la ORA: el nombre de cada columna (cultivo)
      archivos   [(origen, destino)] de lo que hay que copiar al sitio
      anios      los anios de los mapas publicados (para el titulo: "2026")
    """
    import re
    carpeta = os.path.join(RAIZ, spec["assets"]["carpeta"])
    if not os.path.isdir(carpeta):
        raise pr.ErrorDeProtocolo("Falta la carpeta de mapas %s que declara %s"
                                  % (carpeta, spec["slug_vista"]))
    patron = re.compile(spec["assets"]["patron"])
    por_cultivo = None
    if spec["periodo"] == "fecha":
        por_cultivo = {c["codigo"]: c["nombre"] for c in spec["cultivos"]}
    entradas = {}
    for nombre in sorted(os.listdir(carpeta)):
        m = patron.match(nombre)
        if not m:
            raise pr.ErrorDeProtocolo(
                "El archivo %s de %s no sigue el patron %s. Renombralo: un mapa no se descarta "
                "en silencio." % (nombre, spec["assets"]["carpeta"], spec["assets"]["patron"]))
        grupo = m.groupdict()
        if por_cultivo is not None and grupo["cultivo"] not in por_cultivo:
            raise pr.ErrorDeProtocolo(
                "El mapa %s de la ORA trae el cultivo %r, que no esta en `cultivos` de %s.yaml. "
                "JC: 'Los cultivos irán apareciendo con otros códigos - FAVOR DE LEER LA LEYENDA "
                "EN LA IMAGEN, SINO ME PREGUNTAN'. Agregalo con su nombre."
                % (nombre, grupo["cultivo"], spec["slug_vista"]))
        desde, hasta, rotulo = periodo_de_mapa_clima(spec, grupo)
        clave = (desde, grupo.get("cultivo") or "")
        entrada = entradas.setdefault(clave, {"desde": desde, "hasta": hasta, "rotulo": rotulo,
                                              "cultivo": grupo.get("cultivo")})
        # Tres archivos por mapa: el original, la miniatura de la grilla y el RECORTE de la
        # provincia, que es el que baja el visor (ver `recorte` en el spec).
        campo = "sde" if grupo.get("sde") else ("mini" if grupo["mini"] else "grande")
        if campo in entrada:
            raise pr.ErrorDeProtocolo("Dos archivos para el mismo mapa en %s: %s y %s."
                                      % (spec["assets"]["carpeta"], entrada[campo], nombre))
        entrada[campo] = nombre
    faltan = sorted(n for e in entradas.values() for n in (e.get("grande"), e.get("mini"))
                    if n and not (e.get("grande") and e.get("mini")))
    if faltan:
        raise pr.ErrorDeProtocolo(
            "Estos mapas de %s no tienen su par original + miniatura: %s. La miniatura (400 px) "
            "se genera una vez y se commitea junto al original (configs/dims/mapas-clima.yaml)."
            % (spec["assets"]["carpeta"], ", ".join(faltan)))

    ventana = spec["ventana"]
    if por_cultivo is None:
        lista = sorted(entradas.values(), key=lambda e: e["desde"], reverse=True)
        lista = lista[:ventana["cuantos"]]
    else:
        fechas = sorted({e["desde"] for e in entradas.values()}, reverse=True)
        fechas = fechas[:ventana["fechas"]]
        for nueva, vieja in zip(fechas, fechas[1:]):
            if (nueva - vieja).days < ventana["dias_minimos_entre_fechas"]:
                raise pr.ErrorDeProtocolo(
                    "La ORA trae fechas a menos de %d dias (%s y %s): la base es semanal y JC "
                    "publica quincenalmente (X90). Cuales fechas van lo decide JC."
                    % (ventana["dias_minimos_entre_fechas"], vieja, nueva))
        orden = [c["codigo"] for c in spec["cultivos"]]
        lista = sorted((e for e in entradas.values() if e["desde"] in fechas),
                       key=lambda e: (-e["desde"].toordinal(), orden.index(e["cultivo"])))

    # Donde se publican las imagenes. Por defecto `mapas/clima/<serie>`, que es de donde
    # salio el mecanismo; una galeria que no es de AgroClima declara la suya (`assets.publico`,
    # el mapa de cultivos).
    bajo = spec["assets"].get("publico") or ("clima/%s" % spec["serie"])
    ruta_publica = "%s/mapas/%s" % (PREFIJO, bajo)
    recorte = (spec.get("georreferencia") or {}).get("recorte")
    medidas_recorte, medidas_original = set(), set()
    mapas, archivos = [], []
    for e in lista:
        ancho, alto = _dimensiones_imagen(os.path.join(carpeta, e["mini"]))
        if por_cultivo is None:
            rotulo = e["rotulo"]
            # El año se le pega al rótulo porque los del SEPA son relativos ("1ra década de
            # septiembre") y sin él dos años se llaman igual. Un rótulo que YA nombra su año no
            # lo repite: el de una campaña se escribe entero en el spec ("Campaña de verano
            # 2024/2025") y quedaba "Campaña de verano 2024/2025 2025".
            anio = str(e["hasta"].year)
            titulo = rotulo if anio in rotulo else "%s %s" % (rotulo, anio)
        else:
            rotulo = "%s %s" % (por_cultivo[e["cultivo"]], e["cultivo"])
            titulo = "%s · %s" % (rotulo, e["rotulo"])
        mapa = {"clave": e["grande"].rsplit(".", 1)[0], "rotulo": rotulo, "titulo": titulo,
                "mini": "%s/%s" % (ruta_publica, e["mini"]),
                "grande": "%s/%s" % (ruta_publica, e["grande"]),
                "ancho": ancho, "alto": alto}
        nombres = [e["grande"], e["mini"]]
        if recorte is not None:
            if not e.get("sde"):
                raise pr.ErrorDeProtocolo(
                    "Al mapa %s de %s le falta su recorte de la provincia (%s-sde). El visor "
                    "baja el recorte y no el pais entero; se genera con "
                    "`python -m pipeline.recorte_sepa --escribir` y se commitea junto al "
                    "original, igual que la miniatura."
                    % (e["grande"], spec["assets"]["carpeta"], e["grande"].rsplit(".", 1)[0]))
            mapa["recorte"] = "%s/%s" % (ruta_publica, e["sde"])
            nombres.append(e["sde"])
            medidas_recorte.add(_dimensiones_imagen(os.path.join(carpeta, e["sde"])))
            medidas_original.add(_dimensiones_imagen(os.path.join(carpeta, e["grande"])))
        mapas.append(mapa)
        for nombre in nombres:
            archivos.append((os.path.join(carpeta, nombre),
                             "public/plataforma/mapas/%s/%s" % (bajo, nombre)))
    if not mapas:
        raise pr.ErrorDeProtocolo("La galeria %s no tiene ningun mapa." % spec["slug_vista"])

    filas, columnas = None, None
    if por_cultivo is not None:
        columnas = ["%s %s" % (c["nombre"], c["codigo"]) for c in spec["cultivos"]]
        filas = []
        for fecha in fechas:
            celdas = []
            for c in spec["cultivos"]:
                indice = next((i for i, e in enumerate(lista)
                               if e["desde"] == fecha and e["cultivo"] == c["codigo"]), None)
                celdas.append(indice)
            filas.append({"titulo": periodo_de_mapa_clima(spec, {"fecha": fecha.strftime(
                "%Y%m%d")})[2], "celdas": celdas})
    # El destacado es el mas reciente: el primero de la grilla (en la ORA, el primer cultivo
    # con imagen en la fecha mas reciente, que es el mismo primero de la lista).
    destacado = 0
    anios = sorted({e["hasta"].year for e in lista})
    # La geometria del recorte EN PIXELES. Una sola caja ubica toda la galeria, asi que si dos
    # recortes no miden lo mismo (o dos originales) la caja estaria mintiendo en alguno: eso
    # corta. Pasarla a grados es cosa de construir_galeria_clima, que es quien tiene la caja
    # del KML.
    recorte_px = None
    if recorte is not None:
        if len(medidas_recorte) != 1 or len(medidas_original) != 1:
            raise pr.ErrorDeProtocolo(
                "Los recortes de %s no miden todos lo mismo (recortes: %s; originales: %s). "
                "Volve a generarlos con `python -m pipeline.recorte_sepa --escribir`."
                % (spec["assets"]["carpeta"], sorted(medidas_recorte), sorted(medidas_original)))
        ancho_r, alto_r = medidas_recorte.pop()
        ancho_o, alto_o = medidas_original.pop()
        if set(recorte) != {"x", "y"}:
            raise pr.ErrorDeProtocolo("%s: `georreferencia.recorte` lleva x e y, nada mas."
                                      % spec["slug_vista"])
        x, y = int(recorte["x"]), int(recorte["y"])
        if x < 0 or y < 0 or x + ancho_r > ancho_o or y + alto_r > alto_o:
            raise pr.ErrorDeProtocolo(
                "%s: el recorte que declara el spec (%d, %d) con el archivo de %dx%d se sale de "
                "la imagen de %dx%d." % (spec["slug_vista"], x, y, ancho_r, alto_r,
                                         ancho_o, alto_o))
        recorte_px = {"x": x, "y": y, "ancho": ancho_r, "alto": alto_r,
                      "ancho_original": ancho_o, "alto_original": alto_o}
    return mapas, destacado, filas, columnas, archivos, anios, recorte_px


def leyenda_del_sepa(id_spec, declarada):
    """La escala de una galeria del SEPA, ESCRITA en el spec (`georreferencia.leyenda`).

    Hasta el 26-oct-2026 era la caja del recuadro que el SEPA dibuja adentro de la imagen y el
    visor la recortaba de ahi. Ahora se transcribe: titulo literal del recuadro y una clase por
    renglon, con su color medido sobre el relleno de la muestra. Pedido de la usuaria
    ("hardcodea la escala de colores... no me gusta que los hayas puesto como imagen"), el
    mismo criterio que la faena equina de SENASA y las caravanas. Dibujada, la escala no
    depende de que la imagen cargue y se lee con la tipografia del sitio.

    `grupo` es el encabezado que el SEPA pone sobre un tramo de la escala ("Disminución",
    "Aumento" en la variacion del agua) y es lo unico que distingue dos clases con el mismo
    texto ("< 30 mm" en los dos grupos), asi que viaja pegado a la clase."""
    if declarada is None:
        return None
    if set(declarada) - {"titulo", "clases"} or not declarada.get("clases"):
        raise pr.ErrorDeProtocolo("%s: `georreferencia.leyenda` lleva `titulo` (opcional) y "
                                  "`clases` (una por renglon de la escala)." % id_spec)
    clases = []
    for clase in declarada["clases"]:
        if set(clase) - {"color", "texto", "grupo"} or not clase.get("color") \
                or not clase.get("texto"):
            raise pr.ErrorDeProtocolo("%s: cada clase de `georreferencia.leyenda` lleva `color`, "
                                      "`texto` y, si el SEPA la agrupa, `grupo`." % id_spec)
        color = str(clase["color"]).upper()
        if not re.fullmatch(r"#[0-9A-F]{6}", color):
            raise pr.ErrorDeProtocolo("%s: el color %r de `georreferencia.leyenda` no es un "
                                      "#RRGGBB." % (id_spec, clase["color"]))
        clases.append({"color": color, "texto": limpiar(clase["texto"]),
                       "grupo": limpiar(clase["grupo"]) if clase.get("grupo") else None})
    return {"titulo": limpiar(declarada.get("titulo") or ""), "clases": clases}


def caja_del_recorte(id_spec, caja, px):
    """La caja en grados del recorte de la provincia, a partir de la caja de la imagen entera y
    de donde cae el recorte en pixeles (site_build.mapas_clima)."""
    if caja.get("rotacion"):
        raise pr.ErrorDeProtocolo(
            "%s: el recorte de la provincia es un rectangulo de la imagen, asi que no se puede "
            "usar con un KML rotado (%g grados). O se ignora la rotacion o se saca `recorte`."
            % (id_spec, caja["rotacion"]))
    ancho_total = caja["este"] - caja["oeste"]
    alto_total = caja["sur"] - caja["norte"]
    return {
        "oeste": caja["oeste"] + ancho_total * px["x"] / float(px["ancho_original"]),
        "este": caja["oeste"] + ancho_total * (px["x"] + px["ancho"]) / float(px["ancho_original"]),
        "norte": caja["norte"] + alto_total * px["y"] / float(px["alto_original"]),
        "sur": caja["norte"] + alto_total * (px["y"] + px["alto"]) / float(px["alto_original"]),
        "rotacion": 0.0,
    }


def construir_galeria_clima(ctx, spec):
    """Una galeria de mapas de AgroClima. Un solo cuadro, SIN filtros: es la hoja de JC, una
    grilla de miniaturas en orden descendente con el popup del original."""
    vista = vista_base(ctx, spec, "galeria.html", [])
    mapas, destacado, filas, columnas, archivos, anios, recorte_px = mapas_clima(spec)
    if len(anios) == 1:
        texto_anios = str(anios[0])
    else:
        texto_anios = "%d-%d" % (anios[0], anios[-1])
    definicion = spec.get("definicion")
    elemento = {
        "titulo": titulo_literal(spec["titulo_protocolo"], anios=texto_anios),
        "subtitulo": spec["subtitulo_cuadro"],
        "pie": spec["fuente"]["pie"],
        "nota": limpiar(spec.get("nota") or ""),
        "mapas": mapas,
        "por_fila": spec.get("por_fila") or len(columnas or []) or 6,
        "destacado": destacado,
    }
    if definicion:
        elemento["definicion"] = {
            "titulo": definicion["titulo"],
            "parrafos": [limpiar(p) for p in definicion["parrafos"]],
            "enlace": definicion.get("enlace")}
    # El VISOR georreferenciado (20-oct-2026): la caja del KML del SEPA que ubica las imagenes
    # de esta galeria en el mapa (configs/dims/sepa-kml.yaml). Las imagenes son las mismas de la
    # galeria; el navegador las dibuja recortadas a la provincia con zoom y transparencia.
    georef = spec.get("georreferencia")
    if georef:
        propia = georef.get("caja")
        if propia:
            # LA CAJA ESCRITA EN EL SPEC, sin KML (el Mapa Nacional de Cultivos, 17-nov-2026).
            # Las galerias del SEPA sacan su caja del KML porque es lo unico que el SEPA
            # publica, y encima corrida (de ahi `caja_ajustada`). Un GeoTIFF trae su
            # georreferencia ADENTRO: `pipeline.mapa_cultivos` la lee del propio archivo,
            # recorta en pixeles enteros e imprime la caja exacta del recorte, que es la que se
            # copia aca. No hay nada que ajustar ni rotacion que decidir.
            if set(propia) != {"norte", "sur", "este", "oeste"}:
                raise pr.ErrorDeProtocolo("%s: `georreferencia.caja` lleva norte, sur, este y "
                                          "oeste." % spec["slug_vista"])
            if georef.get("kml") or georef.get("caja_ajustada") or georef.get("recorte"):
                raise pr.ErrorDeProtocolo(
                    "%s: con `georreferencia.caja` no van `kml`, `caja_ajustada` ni `recorte`: "
                    "la caja ya es la de la imagen publicada." % spec["slug_vista"])
            caja = {k: float(v) for k, v in propia.items()}
            caja["rotacion"] = 0.0
        else:
            ruta = os.path.join(RAIZ, "configs", "dims", "sepa-kml", georef["kml"] + ".kml")
            if not os.path.exists(ruta):
                raise pr.ErrorDeProtocolo("%s pide el KML %s, que no esta en "
                                          "configs/dims/sepa-kml/ (correr python -m "
                                          "pipeline.sepa_kml)."
                                          % (spec["slug_vista"], georef["kml"]))
            caja = sepa_kml.caja(ruta)
            if georef.get("rotacion") == "ignorar":
                caja["rotacion"] = 0.0
            elif georef.get("rotacion") != "usar":
                raise pr.ErrorDeProtocolo("%s: `georreferencia.rotacion` tiene que ser usar o "
                                          "ignorar." % spec["slug_vista"])
        # La caja del KML corrida unos px respecto de los limites que dibuja la imagen: el spec
        # puede traer la caja medida contra esos limites (ver el comentario en cada spec).
        ajustada = georef.get("caja_ajustada")
        if ajustada and not propia:
            if set(ajustada) != {"norte", "sur", "este", "oeste"}:
                raise pr.ErrorDeProtocolo("%s: `georreferencia.caja_ajustada` lleva norte, sur, "
                                          "este y oeste." % spec["slug_vista"])
            if caja["rotacion"] and georef["rotacion"] == "usar":
                raise pr.ErrorDeProtocolo("%s: la caja ajustada se mide sin rotacion; con "
                                          "`caja_ajustada` va `rotacion: ignorar`." % spec["slug_vista"])
            caja.update({k: float(v) for k, v in ajustada.items()})
        # La ESCALA fija al costado del mapa (26-oct-2026; JC, revision del 16-oct: "LOS MAPAS
        # DE AGROCLIMA ... NO CONTIENEN LAS ESCALAS ... ¿Y SI SE DIVIDE LA PANTALLA ... LA
        # ESCALA QUE NO VARIE Y EN EL OTRO 80% PONEMOS EL MAPA AMPLIABLE?"). Sin `leyenda` el
        # visor sale sin ella (la escala queda solo en "Mostrar todo el país").
        elemento["visor"] = {"caja": caja, "geojson": GEOJSON,
                             "kml": (georef["kml"] + ".kml") if georef.get("kml") else None,
                             # Si la IMAGEN trae los limites departamentales dibujados. Las
                             # del SEPA si, y el visor se los saca para dibujar los suyos,
                             # finos; un raster clasificado como el de cultivos no los trae y
                             # pasarlo por esa limpieza le borra las clases oscuras o escasas.
                             "limpiar_lineas": georef.get("lineas_en_la_imagen", True),
                             # Quien publica la imagen: sale en "Escala del X para este
                             # producto", en la nota y en la pantalla de carga. Por defecto el
                             # SEPA, que es para quien se escribio el visor.
                             "organismo": georef.get("organismo") or "SEPA",
                             # Si la imagen publicada cubre mas que la provincia. Sin eso,
                             # "Mostrar todo el pais" dibujaria el recorte de la provincia
                             # estirado sobre las vecinas.
                             "imagen_del_pais": georef.get("imagen_del_pais", True),
                             "nota": limpiar(georef["nota"]),
                             "leyenda": leyenda_del_sepa(spec["slug_vista"], georef.get("leyenda"))}
        # La caja del RECORTE de la provincia, en grados. Sale de una regla de tres sobre la
        # caja de la imagen entera: el recorte son pixeles enteros del original, sin reescalar,
        # asi que la cuenta es exacta y el visor apunta igual que antes.
        if recorte_px:
            elemento["visor"]["recorte"] = caja_del_recorte(spec["slug_vista"], caja, recorte_px)
        # PRECARGA (27-oct-2026, "los mapas demoran mucho en cargar"): el mapa con el que abre
        # el visor viaja a la PAGINA -no al combo- para que el HTML lo pida de entrada. El
        # combo se baja despues del script, y los limites despues del combo: hasta hoy la
        # imagen mas pesada de la pagina era lo ultimo en salir a pedirse.
        elemento["precarga"] = mapas[destacado].get("recorte") or mapas[destacado]["grande"]
    if filas is not None:
        elemento["filas"] = filas
        # `cabeceras` y no `columnas`: `columnas` es la clave de las TABLAS y
        # verificar_subtitulos la lee como tal.
        elemento["cabeceras"] = columnas
        elemento["por_fila"] = len(columnas)
        elemento["nota"] = elemento["nota"] or (
            "Cuando en una fecha no hay mapa de un cultivo, su lugar queda en blanco.")
    vista["combos"][""] = {"elementos": [elemento]}
    vista["imagenes_a_copiar"] = archivos
    return vista


# --------------------------------------------------------------------------
# Tipo de vista `documentos`: una lista de documentos con link (hoy los PDF de INTA AgroMet,
# hoja "ClimAGM" de la maqueta de clima, 2008-informes-agromet.yaml)
# --------------------------------------------------------------------------
def documentos_declarados(spec):
    """(publicacion, ejemplares de la ventana, todos los archivos declarados) de la lista que
    declara el spec. Cada ejemplar: numero, fecha, archivo, bytes (y lo demas que traiga el YAML).

    Corta si la lista no esta del mas nuevo al mas viejo (numeros y fechas estrictamente
    descendentes) o si repite un archivo: el orden de la pagina es el del YAML y un error de
    tipeo no se puede publicar en silencio."""
    declarado = spec["documentos"]
    lista = pr.cargar_yaml(os.path.join(RAIZ, declarado["lista"]))
    ejemplares = lista["ejemplares"]
    for e in ejemplares:
        if not isinstance(e.get("fecha"), datetime.date):
            raise pr.ErrorDeProtocolo("%s: el ejemplar %r no tiene una fecha AAAA-MM-DD."
                                      % (declarado["lista"], e.get("numero")))
        for campo in ("numero", "archivo", "bytes"):
            if e.get(campo) in (None, ""):
                raise pr.ErrorDeProtocolo("%s: al ejemplar %r le falta `%s`."
                                          % (declarado["lista"], e.get("numero"), campo))
    for nuevo, viejo in zip(ejemplares, ejemplares[1:]):
        if not (nuevo["numero"] > viejo["numero"] and nuevo["fecha"] > viejo["fecha"]):
            raise pr.ErrorDeProtocolo(
                "%s no esta del mas nuevo al mas viejo: Nº %s (%s) va antes que Nº %s (%s). Un "
                "ejemplar nuevo se agrega ARRIBA de todo." % (
                    declarado["lista"], nuevo["numero"], nuevo["fecha"], viejo["numero"],
                    viejo["fecha"]))
    archivos = [e["archivo"] for e in ejemplares]
    if len(set(archivos)) != len(archivos):
        raise pr.ErrorDeProtocolo("%s declara dos veces el mismo archivo." % declarado["lista"])
    return lista["publicacion"], ejemplares[:declarado["ventana"]["cuantos"]], archivos


def construir_documentos(ctx, spec):
    """Una lista de documentos con link, en una grilla de `por_fila` columnas y del mas nuevo al
    mas viejo, con una tapa opcional a la izquierda. Un solo cuadro, SIN filtros.

    Los documentos NO viven en el repo: los baja pipeline/sharepoint.py a
    <raw>/documentos/<carpeta>/ (configs/origen-sharepoint.yaml, `documentos`) y el build copia
    los de la ventana a public/plataforma/documentos/<carpeta>/. Corta si falta uno declarado o
    si su tamaño no es el declarado (el link apuntaria a otro archivo). Un PDF de la carpeta que
    no esta declarado NO se publica y se avisa: es el paso intermedio normal cuando JC sube uno
    nuevo y todavia nadie le escribio numero y fecha, y no tiene que frenar la publicacion del
    resto del sitio."""
    from pipeline.rutas import DIR_DOCUMENTOS
    declarado = spec["documentos"]
    publicacion, ejemplares, todos = documentos_declarados(spec)
    carpeta = os.path.join(DIR_DOCUMENTOS, declarado["carpeta"])
    if not os.path.isdir(carpeta):
        raise pr.ErrorDeProtocolo(
            "No esta la carpeta de documentos %s (la pide %s). Se baja de SharePoint con: "
            "python -m pipeline.sharepoint --destino <carpeta raw> --solo-documentos"
            % (carpeta, spec["slug_vista"]))
    presentes = sorted(n for n in os.listdir(carpeta) if n.lower().endswith(".pdf"))
    for nombre in presentes:
        if nombre not in todos:
            print("[site]   AVISO   %-40s PDF no declarado en %s, no se publica: %s"
                  % (spec["slug_vista"], declarado["lista"], nombre))
    ruta_publica = "%s/documentos/%s" % (PREFIJO, declarado["carpeta"])
    documentos, archivos = [], []
    for e in ejemplares:
        origen = os.path.join(carpeta, e["archivo"])
        if not os.path.exists(origen):
            raise pr.ErrorDeProtocolo(
                "Falta el PDF %s del ejemplar Nº %s en %s (declarado en %s)."
                % (e["archivo"], e["numero"], carpeta, declarado["lista"]))
        tamanio = os.path.getsize(origen)
        if tamanio != e["bytes"]:
            raise pr.ErrorDeProtocolo(
                "El PDF %s pesa %d bytes y %s declara %d: no es el archivo verificado."
                % (e["archivo"], tamanio, declarado["lista"], e["bytes"]))
        rotulo = declarado["rotulo"].format(numero=e["numero"],
                                            fecha=fecha_de_ejemplar(e["fecha"]))
        documentos.append({
            "numero": e["numero"], "rotulo": rotulo,
            "accesible": declarado["rotulo_accesible"].format(publicacion=publicacion,
                                                              rotulo=rotulo),
            "href": "%s/%s" % (ruta_publica, e["archivo"]),
            "formato": declarado.get("formato", "")})
        archivos.append((origen, "public/plataforma/documentos/%s/%s"
                         % (declarado["carpeta"], e["archivo"])))
    elemento = {
        "titulo": spec["titulo_protocolo"],
        "subtitulo": spec["subtitulo_cuadro"],
        "pie": spec["fuente"]["pie"],
        "nota": limpiar(spec.get("nota") or ""),
        "documentos": documentos,
        "por_fila": declarado.get("por_fila") or 4,
    }
    portada = declarado.get("portada")
    if portada:
        documento = next((d for d in documentos if d["numero"] == portada["numero"]), None)
        if documento is None:
            raise pr.ErrorDeProtocolo(
                "La tapa de %s es del Nº %s, que no esta en la ventana publicada."
                % (spec["slug_vista"], portada["numero"]))
        if documento is not documentos[0]:
            print("[site]   AVISO   %-40s la tapa es del Nº %s y el ultimo ejemplar es el Nº %s"
                  % (spec["slug_vista"], portada["numero"], documentos[0]["numero"]))
        ruta = os.path.join(DIR_ASSETS, portada["imagen"])
        if not os.path.exists(ruta):
            raise pr.ErrorDeProtocolo("La tapa de %s pide site/assets/%s, que no existe."
                                      % (spec["slug_vista"], portada["imagen"]))
        ancho, alto = _dimensiones_imagen(ruta)
        elemento["portada"] = {"imagen": "%s/%s" % (PREFIJO, portada["imagen"]),
                               "alt": portada["alt"], "ancho": ancho, "alto": alto,
                               "rotulo": documento["rotulo"], "href": documento["href"],
                               "accesible": documento["accesible"]}
        archivos.append((ruta, "public/plataforma/" + portada["imagen"]))
    vista = vista_base(ctx, spec, "documentos.html", [])
    vista["combos"][""] = {"elementos": [elemento]}
    vista["imagenes_a_copiar"] = archivos
    return vista


def resolver_tarjetas(tablero, url_de):
    """Las URL de las tarjetas de la portada de AgroClima, que el constructor deja como id de
    spec. Un destino que no se publica en ninguna seccion corta la corrida: una tarjeta no
    puede llevar a una pagina que no existe."""
    for combo in tablero["combos"].values():
        for panel in combo.get("paneles", {}).values():
            if panel.get("tarjetas"):
                panel["tarjetas"] = [
                    t for t in panel["tarjetas"]
                    if not t.get("enlaces")
                    or any(not str(e.get("destino") or "").startswith("sid:")
                           or e["destino"] in url_de for e in t["enlaces"])]
            for tarjeta in panel.get("tarjetas") or []:
                # Un link a una pagina de ganaderia DENTRO del SID (`sid:<spec>`) que no se
                # publico -porque esa pagina no tiene datos por departamento- no se ofrece, y la
                # especie que se queda sin ninguno tampoco (texto de JC en "SID Ingreso").
                if tarjeta.get("enlaces"):
                    tarjeta["enlaces"] = [
                        e for e in tarjeta["enlaces"]
                        if not str(e.get("destino") or "").startswith("sid:")
                        or e["destino"] in url_de]
                for enlace in tarjeta.get("enlaces") or []:
                    destino = enlace.pop("destino", None)
                    if destino and destino not in url_de:
                        raise pr.ErrorDeProtocolo(
                            "El enlace %r de la tarjeta %r de %s lleva a %s, que no se publica "
                            "en ninguna seccion." % (enlace["texto"], tarjeta["titulo"],
                                                     tablero["slug"], destino))
                    enlace["href"] = url_de[destino] if destino else None
                destino = tarjeta.pop("destino", None)
                # Una tarjeta que lleva al visor del organismo ya trae su URL entera: no se
                # resuelve contra `url_de` y se marca para abrirla en otra pestaña.
                if tarjeta.get("externo"):
                    tarjeta["href"] = tarjeta.pop("externo")
                    # RF24.2: el visor que se puede incrustar se abre ADENTRO del sitio. El
                    # `href` se conserva igual a proposito -sigue siendo un `<a>` con su URL,
                    # asi que un Ctrl+clic o el boton del medio abren el visor del organismo
                    # como siempre- y lo unico que cambia es que el clic normal lo muestra en
                    # el popup. Si el JS no corre, el enlace funciona igual.
                    tarjeta["fuera_del_sitio"] = not tarjeta.get("visor_embebido")
                    continue
                if not destino:
                    tarjeta["href"] = None
                    continue
                if destino not in url_de:
                    raise pr.ErrorDeProtocolo(
                        "La tarjeta %r de %s lleva a %s, que no se publica en ninguna seccion."
                        % (tarjeta["titulo"], tablero["slug"], destino))
                tarjeta["href"] = url_de[destino]


TABLEROS = {
    "tablero-cultivos-extensivos": construir_tablero_cultivos,
    "tablero-cultivos-intensivos": construir_tablero_intensivos,
    "tablero-pasturas-forrajes": construir_tablero_forrajeras,
    "tablero-movimientos-hacienda": construir_tablero_hacienda,
    "tablero-stock-bovino": construir_tablero_stock,
    # General > Infraestructura y riesgo (capas del IGN, 14-oct-2026)
    "tablero-infraestructura-y-riesgo": construir_tablero_red_vial,
    "tablero-infraestructura-amenazas": construir_tablero_amenazas,
    # Mapas > las capas del INTA, UN MAPA POR CAPA (JC, 27-nov-2026, backlog 143: "DEJEMOS LOS
    # MAPAS INDIVIDUALES"). Reemplazan a "Suelos y uso del suelo" y "Cuencas y cursos de agua"
    # (tablero-mapas-suelos/agua.yaml, ahora `no-publicada`), que juntaban varias capas en un
    # visor. Usan el MISMO constructor que Infraestructura: es la misma maqueta -titulo y mapa
    # a toda la pagina- y lo que cambia lo declara el spec (una capa fija, sin control).
    "tablero-mapas-inta-aptitud-tierras": construir_tablero_red_vial,
    "tablero-mapas-inta-zonificacion-uso-suelo": construir_tablero_red_vial,
    "tablero-mapas-inta-cobertura-suelo": construir_tablero_red_vial,
    "tablero-mapas-inta-areas-deforestadas": construir_tablero_red_vial,
    "tablero-mapas-inta-cuencas-hidricas": construir_tablero_red_vial,
    "tablero-mapas-inta-cursos-de-agua": construir_tablero_red_vial,
    # La septima capa del INTA, el suelo de Santiago del Estero (30-nov-2026): entro con la
    # regla ya puesta, asi que nace como pagina propia y no como una capa mas de Suelos.
    "tablero-mapas-inta-suelo-sde": construir_tablero_red_vial,
    # Mapas > Bosques nativos: el OTBN del Ministerio de Ambiente (el mapa rojo/amarillo/verde
    # que JC pidio el 30-nov-2026). No es del INTA, pero se publica con la misma regla: una
    # sola capa, la del organismo, sin nada nuestro encima.
    "tablero-mapas-bosques": construir_tablero_red_vial,
    # AgroClima (maqueta "0000000000 Maqueta Clima 1.xlsx", 14-oct-2026)
    "tablero-agroclima": construir_tablero_agroclima,
    # Mapas · portada del area (JC, 15-nov-2026, punto 3.b)
    "tablero-mapas-ingreso": construir_tablero_mapas_ingreso,
    "tablero-agroclima-estaciones": construir_tablero_estaciones,
    # Ganaderia: portada de la rama (maqueta "Maqueta INGRESO a GANADERIA.xlsx", 15-oct-2026)
    "tablero-ganaderia-ingreso": construir_tablero_ganaderia_ingreso,
    # SID (maqueta "0000000000 Maqueta SID 1.xlsx", 20-oct-2026)
    "tablero-sid": construir_tablero_sid,
    "tablero-sid-agricultura": construir_tablero_sid_agricultura,
    "tablero-sid-ganaderia": construir_tablero_sid_ganaderia,
}


def constructor_de_tablero(slug, spec):
    """El constructor de un tablero: por slug, o por FAMILIA para las especies de stock.

    Un tablero con `familia: stock-<especie>` se arma siempre con el constructor de stock, asi
    que sumar una especie es escribir su comunes y su spec, sin tocar este archivo.
    """
    if slug in TABLEROS:
        return TABLEROS[slug]
    # Un tablero sobre una base que ya tiene contexto propio (la 48) y que se arma con el motor
    # de stock lo declara asi: `constructor: stock` (pagina Indicadores de bovinos).
    if spec.get("tipo") == "tablero" and spec.get("constructor") == "stock":
        return construir_tablero_stock
    if spec.get("tipo") == "tablero" and str(spec.get("familia") or "").startswith("stock-"):
        return construir_tablero_stock
    if spec.get("tipo") == "tablero" and str(spec.get("familia") or "").startswith(
            "movimientos-"):
        return construir_tablero_movimientos
    if spec.get("tipo") == "tablero" and str(spec.get("familia") or "").startswith("leche-"):
        return construir_tablero_leche
    if spec.get("tipo") == "tablero" and str(spec.get("familia") or "").startswith("faena-"):
        return construir_tablero_faena
    if spec.get("tipo") == "tablero" and str(spec.get("familia") or "").startswith(
            "regimenes-"):
        return construir_tablero_regimenes
    if spec.get("tipo") == "tablero" and str(spec.get("familia") or "").startswith("apicola"):
        return construir_tablero_apicola
    return None


def constructor_de_vista(spec):
    """El constructor de una vista que no esta en CONSTRUCTORES: por tipo y familia. Una galeria
    de AgroClima se arma siempre igual, asi que sumar un producto de SEPA es escribir su spec y
    copiar sus imagenes, sin tocar este archivo."""
    if spec.get("tipo") == "galeria" and spec.get("familia") == ContextoAgroclima.familia:
        return construir_galeria_clima
    # Una lista de documentos con link: el spec dice que lista y que carpeta (sin codigo).
    if spec.get("tipo") == "documentos":
        return construir_documentos
    return None


def anotar_abreviaturas(tablero):
    """Unidades abreviadas con asterisco y aclaracion al pie (formato_v1.unidades_abreviadas).

    Los indicadores compactan a partir del millon ("3,04 M ha"). JC pide que toda unidad
    abreviada lleve asterisco y su aclaracion en la misma pantalla; la nota se arma solo con
    las abreviaturas que ese combo realmente usa.
    """
    larga = {"ha": "hectáreas", "tn": "toneladas", "kg/ha": "kilos por hectárea",
             "cabezas": "cabezas", "dte": "documentos"}
    for combo in tablero["combos"].values():
        # Un tablero puede no tener indicadores: la maqueta "Agri 2" de JC va de los selectores
        # directo a los paneles (tablero-cultivos-intensivos.indicadores.estado). Sin tarjetas
        # no hay unidad que abreviar y no hay nota que escribir.
        if "kpis" not in combo:
            continue
        usadas = []
        for kpi in combo["kpis"]:
            unidad = kpi.get("unidad") or ""
            if not unidad.startswith("M "):
                continue
            # Los kpis se COMPARTEN entre combos (se calculan una vez por periodo y se reusan
            # con cada variable del mapa): la anotacion tiene que ser idempotente.
            if not unidad.endswith("*"):
                kpi["unidad"] = unidad + "*"
            base = unidad[2:].rstrip("*")
            if base not in usadas:
                usadas.append(base)
        # La nota puede venir escrita por el constructor del tablero (en cultivos intensivos
        # trae la aclaracion de JC sobre la superficie estimada): se le SUMA la de las
        # abreviaturas, no se la pisa.
        propia = combo.get("kpis_nota") or ""
        asterisco = ("* " + " · ".join(
            "M %s: millones de %s" % (u, larga.get(u, u)) for u in usadas)) if usadas else ""
        combo["kpis_nota"] = " ".join(t for t in (propia, asterisco) if t)


def verificar_tablero(tablero):
    """Un panel sin pie de fuente no sale. La cita al pie es obligatoria y la pidio JC."""
    for clave, combo in tablero["combos"].items():
        # El layout dibuja 4 tarjetas; un combo puede llenar menos cuando la agregacion no es
        # legal (cultivo "Todos": queda solo la produccion, formato_v1.agregacion). Cero
        # indicadores es un error, SALVO en un tablero que declara no tenerlos: la maqueta
        # "Agri 2" de JC no dibuja tarjetas y va de los selectores directo a los paneles
        # (tablero-cultivos-intensivos.indicadores.estado). "Sin tarjetas" y "la tarjeta salio
        # vacia" tienen que poder distinguirse: por eso la ausencia de la clave, y no una
        # lista vacia.
        # La disposicion en COLUMNAS dibuja la banda de tarjetas con `auto-fit`, asi que
        # admite una quinta (la portada de Infraestructura y riesgo: km de red por jerarquia,
        # vias activas y estaciones). Las otras siguen en 4: la del mockup es una grilla fija.
        maximo = 5 if tablero["paneles"].get("disposicion") == "columnas" else 4
        if "kpis" in combo and not 1 <= len(combo["kpis"]) <= maximo:
            raise pr.ErrorDeProtocolo(
                "El tablero %s tiene %d indicadores en %s y el layout admite de 1 a %d"
                % (tablero["slug"], len(combo["kpis"]), clave, maximo))
        for nombre, panel in combo["paneles"].items():
            if not panel.get("vacio") and not panel.get("pie"):
                raise pr.ErrorDeProtocolo(
                    "El panel %s del tablero %s no tiene pie de fuente (%s)"
                    % (nombre, tablero["slug"], clave))
    verificar_comparaciones(tablero)


def verificar_comparaciones(tablero):
    """Un cuadro que ofrece cruzar datos tiene que poder hacerlo.

    Misma regla que con los botones: no se dibuja un control que no hace nada. Se verifica que
    cada segunda medida declarada en el spec aparezca en el payload de alguna combinacion
    (`medidas_extra`); si ninguna la trae, el desplegable seria un adorno. "Alguna" y no
    "todas" a proposito: hay combinaciones donde la medida no es legal y ahi no se ofrece (el
    cultivo "Todos", donde la superficie no se suma entre estaciones).
    """
    for nombre, definicion in tablero["paneles"].items():
        if not isinstance(definicion, dict):
            continue
        pedidas = ((definicion.get("comparacion") or {}).get("medidas") or {}).get("opciones")
        if not pedidas:
            continue
        ofrecidas = set()
        for combo in tablero["combos"].values():
            panel = combo["paneles"].get(nombre) or {}
            for extra in panel.get("medidas_extra") or []:
                ofrecidas.add(extra["id"])
        faltan = [o["v"] for o in pedidas if o["v"] not in ofrecidas]
        if faltan:
            raise pr.ErrorDeProtocolo(
                "El panel %s del tablero %s ofrece comparar con %s y ninguna combinacion trae "
                "esa serie en `medidas_extra`" % (nombre, tablero["slug"], ", ".join(faltan)))


def verificar_subtitulos(ctx, vista):
    """Protocolo: "todo subtitulo nombra la unidad".

    Los cuadros de una sola unidad la declaran en `unidad` y se verifica contra el subtitulo.
    Dos casos no entran en esa regla y se resuelven distinto, no se saltean:
      - la ficha del departamento mezcla ha, tn, kg/ha y %: la unidad va en cada encabezado de
        columna, y eso es lo que se verifica.
      - la tabla de posiciones no tiene unidad (las celdas son puestos): queda anotada.
    """
    sin_unidad = []
    for combo in vista["combos"].values():
        for elemento in combo["elementos"]:
            unidad = elemento.get("unidad")
            if unidad:
                pr.verificar_subtitulo(ctx.protocolo, elemento["subtitulo"], unidad,
                                       "%s (%s)" % (vista["slug"], elemento["titulo"]))
            elif elemento.get("columnas"):
                numericas = [c for c in elemento["columnas"] if c["num"]]
                sin_marca = [c["etiqueta"] for c in numericas
                             if "(" not in c["etiqueta"] and "%" not in c["etiqueta"]]
                if sin_marca:
                    sin_unidad.append((vista["slug"], sin_marca))
            else:
                sin_unidad.append((vista["slug"], []))
    return sin_unidad


# ===========================================================================
# Verificaciones sobre la vista terminada
# ===========================================================================
def verificar_vista(ctx, vista):
    spec = vista["spec"]
    if not vista["combos"]:
        raise pr.ErrorDeProtocolo("La vista %s quedo sin ninguna combinacion con datos"
                                  % vista["slug"])
    clave = clave_de(vista, defaults_de(vista))
    if clave not in vista["combos"]:
        raise pr.ErrorDeProtocolo("La vista %s no tiene datos para sus propios defaults (%s)"
                                  % (vista["slug"], clave))
    vista["clave_default"] = clave
    vista["elementos_default"] = vista["combos"][clave]["elementos"]

    # El spec declara el titulo que TIENE que salir de sus componentes. Se verifica que el
    # compositor lo produzca exactamente, en alguna de las combinaciones de la vista: los specs
    # de departamento escriben su ejemplo con MORENO, que no es el default de la pagina.
    esperados = spec.get("titulo_protocolo_ejemplo")
    if esperados:
        esperados = esperados if isinstance(esperados, list) else [esperados]
        generados = set()
        for combo in vista["combos"].values():
            for elemento in combo["elementos"]:
                titulo = elemento["titulo"]
                generados.add(titulo)
                generados.add(titulo.split(ctx.protocolo["tipografia"]["separador_titulo"], 1)[-1])
        for esperado in esperados:
            if esperado not in generados:
                raise pr.ErrorDeProtocolo(
                    "%s: el compositor nunca produce el `titulo_protocolo_ejemplo` del spec.\n"
                    "  esperado: %s" % (vista["slug"], esperado))

    for combo in vista["combos"].values():
        for elemento in combo["elementos"]:
            if not elemento.get("titulo"):
                raise pr.ErrorDeProtocolo("%s: hay un cuadro sin titulo" % vista["slug"])
            if not elemento.get("pie"):
                raise pr.ErrorDeProtocolo("%s: hay un cuadro sin pie de fuente" % vista["slug"])
            pr.verificar_guiones(elemento["titulo"])
            for eje in (elemento.get("eje"), elemento.get("eje2")):
                if eje and len(eje["etiquetas"]) < 5:
                    raise pr.ErrorDeProtocolo(
                        "%s: un eje quedo con %d marcas (el protocolo exige 5)"
                        % (vista["slug"], len(eje["etiquetas"])))


def aplicar_gate(vista):
    """sensibilidad: comparativo sin `aprobado_por` -> no se publica, va a _privado/."""
    spec = vista["spec"]
    sensible = spec.get("sensibilidad") == "comparativo" or spec.get("publicable") is False
    aprobado = spec.get("aprobado_por")
    if sensible and not aprobado:
        vista["publicable"] = False
        vista["motivo_reserva"] = (
            "Compara a Santiago del Estero con otras provincias o con el total del país. "
            "CLAUDE.md trata ese material como sensible: no se publica sin decisión escrita de "
            "Francisco registrada en el spec (%s.yaml, campo aprobado_por). Esta página no está "
            "enlazada desde ninguna parte del sitio." % spec["slug_vista"])
    else:
        vista["publicable"] = True
    return vista


# ===========================================================================
# Escritura del sitio
# ===========================================================================
class Escritor:
    def __init__(self, destino):
        self.destino = destino
        self.escritos = []

    def texto(self, ruta_relativa, contenido):
        ruta = os.path.join(self.destino, ruta_relativa)
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        datos = contenido.encode("utf-8")
        with open(ruta, "wb") as f:
            f.write(datos)
        self.escritos.append((ruta_relativa, hashlib.sha256(datos).hexdigest()))
        return len(datos)

    def binario(self, ruta_relativa, datos):
        """Un archivo que el build GENERA y no es texto (hoy: los PNG de icono sin su fondo)."""
        ruta = os.path.join(self.destino, ruta_relativa)
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        with open(ruta, "wb") as f:
            f.write(datos)
        self.escritos.append((ruta_relativa, hashlib.sha256(datos).hexdigest()))
        return len(datos)

    def copia(self, origen, ruta_relativa):
        with open(origen, "rb") as f:
            datos = f.read()
        ruta = os.path.join(self.destino, ruta_relativa)
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        with open(ruta, "wb") as f:
            f.write(datos)
        self.escritos.append((ruta_relativa, hashlib.sha256(datos).hexdigest()))
        return len(datos)


def json_determinista(objeto):
    return json.dumps(objeto, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")) + "\n"


def fecha_de_la_entrega():
    """Sale del manifiesto de la entrega, no del reloj (regla del agente)."""
    dir_entregas = os.path.join(DIR_CONFIGS, "entregas")
    fechas = []
    for nombre in sorted(os.listdir(dir_entregas)):
        if not nombre.endswith(".yaml"):
            continue
        manifiesto = pr.cargar_yaml(os.path.join(dir_entregas, nombre))
        for archivo in manifiesto.get("archivos") or []:
            if archivo.get("fecha_archivo"):
                fechas.append(str(archivo["fecha_archivo"]))
    if not fechas:
        raise pr.ErrorDeProtocolo("No hay ninguna fecha de entrega en configs/entregas/")
    return fecha_larga(max(fechas))


MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio",
         "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


def fecha_larga(iso):
    anio, mes, dia = iso.split("-")
    return "%d de %s de %s" % (int(dia), MESES[int(mes) - 1], anio)


def limpiar_destino():
    """Borra lo que genera este build en el sitio, sin tocar el codigo del sitio."""
    for nombre in GENERADOS_PUBLICOS:
        ruta = os.path.join(DIR_PUBLICO, nombre)
        if os.path.isdir(ruta):
            shutil.rmtree(ruta)
    logo = (pr.cargar_theme().get("logo_provincia") or {}).get("archivo")
    if logo and os.path.exists(os.path.join(DIR_PUBLICO, logo.lstrip("/"))):
        os.remove(os.path.join(DIR_PUBLICO, logo.lstrip("/")))
    for ruta in (DIR_CONTENIDO, DIR_ESTILOS):
        if os.path.isdir(ruta):
            shutil.rmtree(ruta)


def entorno_jinja():
    """Jinja queda solo para el CSS (site/templates/pivotal.css.j2): el HTML lo dibuja web/.

    Sin autoescape: es CSS, no HTML. Con autoescape las comillas de las familias tipograficas
    salian como &#39; y el navegador descartaba en silencio la pila de `--rotulos`.
    """
    entorno = Environment(
        loader=FileSystemLoader(DIR_TEMPLATES),
        autoescape=False,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    return entorno


# ---------------------------------------------------------------------------
# Reparto de filtros entre las dos barras (rediseño 2026-08-03)
# ---------------------------------------------------------------------------
# Los badges que rotulaban la FORMA del cuadro ("Anillo", "Mapa", "Barras") se sacaron el
# 10-ago-2026 por regla de JC (_protocolo-presentacion.formato_v1.sin_leyendas_de_tipo_de_grafico:
# "Por favor sacarle las leyendas del tipo de gráfico"). Al usuario no le importa el tipo;
# le importa el dato.

# Cuantas opciones aguanta una fila de chips antes de que convenga un desplegable. Arriba de
# esto (los 27 departamentos, por ejemplo) los chips ocupan media pantalla y dejan de ayudar.
MAXIMO_CHIPS = 18


def repartir_filtros(filtros):
    """Reparte los filtros entre la banda verde (periodo), la barra de chips, el selector
    grande y los paneles.

    La `zona` la declara el filtro; el que no la declara va a la barra de chips, que es el
    default seguro. `selector` es la grilla de cajitas con icono del tema del 10-ago
    (tema_visual.chips_cultivo): se dibuja DENTRO de la grilla del tablero, no en una barra.
    El `control` (chips o desplegable) se decide por cantidad de opciones.
    Devuelve (periodo, barra, selector) y deja anotado el resto para el panel que corresponda.
    """
    periodo, barra, selector = [], [], []
    for filtro in filtros:
        filtro.setdefault("zona", "barra")
        filtro["control"] = ("chips" if len(filtro["opciones"]) <= MAXIMO_CHIPS else "select")
        if filtro["zona"] == "periodo":
            filtro["control"] = "chips"
            periodo.append(filtro)
        elif filtro["zona"] == "barra":
            barra.append(filtro)
        elif filtro["zona"] == "selector":
            filtro["control"] = "chips"
            selector.append(filtro)
    return periodo, barra, selector


def normalizar_paneles(vista):
    """Dos pasadas sobre los cuadros de cada combinacion, justo antes de escribir el JSON.

    1. EJE ROTULADO. Todo cuadro con eje de VALORES rotula su escala (protocolo,
       `eje_vertical`). Regla de JC ratificada el 29-sep-2026: "en el eje vertical, la escala
       debe tener un minimo de 5 valores". Un eje sin ninguna etiqueta no cumple -son cero
       valores- y es lo mismo que JC ya habia reclamado el 10-ago ("no esta el eje vertical y
       tampoco la escala"). El spec puede seguir declarando `eje_visible`, pero aca se fuerza:
       no queda ningun cuadro con la escala muda.
    2. ACLARACIONES. Titulos y subtitulos de cuadro se parten en pedazos marcando los terminos
       del glosario (protocolo, `formato_v1.aclaraciones_de_terminos`). Es donde estan las
       palabras que JC quiere explicar -"superficie cosechada", "rendimiento", "cabezas"-
       porque el titulo cambia con lo que el usuario elige. El texto plano sigue viajando: si
       un titulo no tiene ningun termino, no se agrega nada y el dibujo no cambia.

    Deja anotado en `vista["terminos"]` que terminos aparecieron, para que la pagina mande al
    navegador solo las definiciones que va a necesitar.
    """
    usados = set(vista.get("terminos") or ())
    for combo in vista["combos"].values():
        for panel in (combo.get("paneles") or {}).values():
            if not isinstance(panel, dict):
                continue
            if panel.get("eje") or panel.get("eje2"):
                panel["eje_visible"] = True
            for campo in ("titulo", "subtitulo"):
                anotar_termino(panel, campo)
                for parte in panel.get(campo + "_partes") or ():
                    if parte.get("termino"):
                        usados.add(parte["termino"])
    vista["terminos"] = usados


def payload_json(vista):
    normalizar_paneles(vista)
    payload = {
        "slug": vista["slug"],
        "tipo": vista["tipo"],
        "filtros": [f["id"] for f in vista["filtros"]],
        # El filtro que es el SUJETO de la pagina: el que la pagina dice ser. El navegador no
        # lo mueve nunca solo. Sin el, al llegar a una combinacion vacia se acomodaba el
        # PRIMER filtro que estuviera sin datos, y en la ficha departamental ese es el
        # departamento: se clickeaba ALBERDI en el mapa con un cultivo que ALBERDI no tiene y
        # la pagina mostraba GUASAYAN, con la URL diciendo todavia ALBERDI. Un dato que no es
        # el que se pidio es el peor error posible. Lo declara la vista; el resto de las
        # paginas no declara ninguno y se sigue acomodando como antes.
        "filtro_sujeto": vista.get("filtro_sujeto"),
        # La capa departamental del tablero de cultivos: {filtros, archivos, nombres, claves}.
        # El navegador baja el archivo del departamento elegido y superpone sus cuadros sobre
        # el combo provincial (ver `capa_departamental_cultivos`). None en todo lo demas.
        "capa_departamental": vista.get("indice_departamental"),
        # El indice del popup "Mas informacion" (seccion 5 de la maqueta): {archivos, nombres}
        # por area. El contenido se baja recien al abrir el popup.
        "capa_informacion": vista.get("indice_informacion"),
        "combos": vista["combos"],
        # Las combinaciones que EXISTEN, ordenadas. Es lo que le permite al navegador apagar
        # las opciones sin datos sin bajar ninguna particion (protocolo,
        # `formato_v1.opciones_sin_datos`): JC pidio que un cultivo sin datos en el
        # departamento elegido "no pueda ponerse activo".
        "claves": sorted(vista["combos"]),
        # El texto del combo vacio lo puede afinar la vista. No todas las combinaciones que
        # faltan faltan por lo mismo: en la base 85, cruzar "documentos" con una categoria no
        # es una laguna del dato, es que la fuente no abre los documentos por categoria, y el
        # mensaje generico lo haria pasar por un agujero.
        "sin_combinacion": vista.get("sin_combinacion")
                           or "No hay datos para esta combinación de filtros.",
        # El motivo que lleva una opcion APAGADA (protocolo, formato_v1.opciones_sin_datos).
        # Es una plantilla con UN slot: el navegador sustituye, no compone. Va al title y al
        # aria-label del chip, asi que se lee con el mouse y con lector de pantalla.
        "sin_opcion": vista.get("sin_opcion")
                      or "Sin datos de {opcion} para lo que está seleccionado.",
        # El mismo motivo, pero cuando hay un departamento elegido: es EL caso que puso JC en
        # su maqueta ("si no hay datos para garbanzo en departamento Alberdi, QUE NO PUEDA
        # PONERSE ACTIVO"), asi que lo dice con sus palabras y no con el texto generico.
        "sin_opcion_departamento": vista.get("sin_opcion_departamento")
                                   or "Sin datos de {opcion} en este departamento.",
    }
    # Las capas del IGN que nombra el tablero (archivo, etiqueta, tooltip, estilo y fuente de
    # cada una; ver `catalogo_del_tablero`). Solo si nombra alguna: el resto de los JSON no
    # cambia ni un byte.
    if vista.get("capas_catalogo"):
        payload["capas"] = vista["capas_catalogo"]
    return payload


def escribir_datos(escritor, vista, carpeta_datos, ruta_publica):
    """Escribe el JSON de la vista. Si la vista declara `particion`, lo parte en un archivo
    por valor de ese filtro: el mapa tiene 600 combinaciones y no tiene sentido que el
    navegador baje las 600 para mostrar una. La pagina baja el indice y una particion.
    """
    payload = payload_json(vista)
    particion = vista.get("particion")
    if not particion:
        escritor.texto("%s/%s.json" % (carpeta_datos, vista["slug"]),
                       json_determinista(payload))
        return "%s/%s.json" % (ruta_publica, vista["slug"])

    indice = [f["id"] for f in vista["filtros"]].index(particion)
    partes = {}
    for clave, combo in vista["combos"].items():
        partes.setdefault(clave.split("|")[indice], {})[clave] = combo
    archivos = {}
    for i, valor in enumerate(sorted(partes, key=pr.clave_alfabetica)):
        nombre = "%s/%s/p%02d.json" % (carpeta_datos, vista["slug"], i)
        escritor.texto(nombre, json_determinista({"combos": partes[valor]}))
        archivos[valor] = "%s/%s/p%02d.json" % (ruta_publica, vista["slug"], i)
    payload["combos"] = {}
    payload["particion"] = particion
    payload["archivos"] = archivos
    escritor.texto("%s/%s.json" % (carpeta_datos, vista["slug"]), json_determinista(payload))
    return "%s/%s.json" % (ruta_publica, vista["slug"])


def escribir_capa_departamental(escritor, tablero, carpeta_datos, ruta_publica, miga=None):
    """Un archivo por departamento con lo que cambia al elegirlo, y su indice en el payload.

    Mismo criterio que la particion de `escribir_datos` y que el panel de precios: el navegador
    baja el departamento que se clickeo y ninguno mas. La capa NO repite el mapa ni el ranking
    (ver `capa_departamental_cultivos`): son justo los dos cuadros que no cambian.
    """
    capa = tablero["capa_departamental"]
    archivos, nombres, claves = {}, {}, {}
    for i, geo in enumerate(sorted(capa)):
        nombre = "%s/%s-dto/%s.json" % (carpeta_datos, tablero["slug"], geo)
        contenido = {"combos": capa[geo]["combos"]}
        # Los cuadros que no dependen de la combinacion van una sola vez (ganaderia).
        if capa[geo].get("comunes"):
            contenido["comunes"] = capa[geo]["comunes"]
        escritor.texto(nombre, json_determinista(contenido))
        archivos[geo] = "%s/%s-dto/%s.json" % (ruta_publica, tablero["slug"], geo)
        nombres[geo] = capa[geo]["nombre"]
        claves[geo] = capa[geo]["claves"]
    # Los filtros que forman la clave del combo los dice el TABLERO, no este archivo: en
    # cultivos extensivos son cultivo y campaña, y en pasturas y forrajes no hay ninguno (la
    # clave es la cadena vacia). Estaban escritos a mano aca y el segundo tablero con capa
    # departamental los heredaba mal.
    return {"filtros": [f["id"] for f in tablero["filtros"] if f.get("zona") != "panel"],
            "archivos": archivos,
            "nombres": nombres, "claves": claves,
            # El texto del ultimo tramo de la miga ("Dto ALBERDI"): plantilla con un slot, que
            # el navegador sustituye. Es como lo escribe JC en su hoja "Agri 1 Dto".
            "miga": miga}


def escribir_capa_informacion(escritor, tablero, carpeta_datos, ruta_publica):
    """Un archivo por CLAVE con el contenido del popup "Mas informacion".

    Que es una clave lo decide cada tablero y viaja al navegador en `capa_informacion_por`:

      - cultivos extensivos: el AREA (`provincia` o el geo_id del departamento elegido). Es la
        seccion 5 de la hoja "Agri 1", que "se refiere a la ampliacion de graficos y datos,
        tanto provinciales como departamentales".
      - cultivos intensivos: el PRODUCTO mas la VARIANTE del boton que se apreto
        (`Cebolla-dtv`). Son dos claves por producto porque JC define dos bloques distintos en
        sus observaciones de la hoja "Agri 2" -"Más información EN DTV:" (celda E71) y
        "Más información EN ESTIMACIONES SUPERFICIES" (celda E79)- y les dibuja un boton a
        cada columna de la maqueta (celdas H54 y AX54).

    Mismo criterio de carga que la capa departamental y que el panel de precios: el navegador
    baja la clave que esta mirando y recien cuando abre el popup. El tablero no carga nada de
    esto para dibujarse.
    """
    capa = tablero["capa_informacion"]
    archivos, nombres = {}, {}
    for clave in sorted(capa):
        nombre = "%s/%s-info/%s.json" % (carpeta_datos, tablero["slug"], clave)
        escritor.texto(nombre, json_determinista({
            # Como se acomodan los cuadros: "tablero" es la grilla tipo dashboard de cultivos
            # intensivos y None es la columna de siempre (cultivos extensivos, que con cuatro
            # bloques no necesita otra cosa). OJO: esto tiene que viajar SI O SI, porque es lo
            # unico que le dice al navegador que ponga la clase `info-tablero`; sin el, el
            # popup se dibuja como columna y la grilla del dashboard no aparece nunca.
            "disposicion": capa[clave].get("disposicion"),
            "bloques": capa[clave]["bloques"],
            # Bloques que dependen de un filtro de la PAGINA y no de la clave del archivo: el
            # 5.3 de extensivos sigue al cultivo elegido. None cuando no hay ninguno.
            "por_valor": capa[clave].get("por_valor"),
            "rankings": capa[clave].get("rankings"),
        }))
        archivos[clave] = "%s/%s-info/%s.json" % (ruta_publica, tablero["slug"], clave)
        nombres[clave] = capa[clave]["nombre"]
    return {"por": tablero["capa_informacion_por"],
            "archivos": archivos, "nombres": nombres}


def escribir_datos_precios(escritor, tablero, carpeta_datos, ruta_publica):
    """Los archivos del panel de precios: uno por especie y modo, con su ruta en cada chip.

    Mismo criterio que la particion de `escribir_datos`: el navegador baja el archivo de la
    especie que esta mirando, en el modo que esta mirando, y ninguno mas. Sin partir, el panel
    bajaria las 159 series de las 16 especies -en los dos modos- para dibujar una sola linea.
    """
    bloque = tablero["precios"]
    rutas = [{} for _ in bloque["archivos"]]
    for i, por_modo in enumerate(bloque["archivos"]):
        for modo in sorted(por_modo):
            nombre = "%s/%s-precios/p%02d-%s.json" % (carpeta_datos, tablero["slug"], i, modo)
            escritor.texto(nombre, json_determinista(por_modo[modo]))
            rutas[i][modo] = "%s/%s-precios/p%02d-%s.json" % (
                ruta_publica, tablero["slug"], i, modo)
    for chip in bloque["pagina"]["chips"]:
        chip["archivos"] = rutas[chip.pop("i")]
    return bloque["pagina"]


def entrada_a_los_tableros(navegacion):
    """La seccion que abre el boton "Ingresar a los tableros" de la portada (`entrada:` en
    site/navegacion.yaml). Devuelve su URL y su titulo para src/tableros/contenido/entrada.json,
    que es lo unico que la landing lee de los tableros (src/lib/dashboard.ts).

    Va por el YAML y no escrita en el sitio porque es la regla de siempre: un segundo lugar
    donde anotar la misma URL se queda viejo. Una entrada que no sea una seccion publicada
    corta la corrida: el boton de la portada no puede llevar a una pagina que no existe."""
    id_entrada = navegacion.get("entrada")
    if not id_entrada:
        raise pr.ErrorDeProtocolo("site/navegacion.yaml no declara `entrada`: es la seccion que "
                                  "abre el boton \"Ingresar a los tableros\" de la portada.")
    seccion = next((s for s in navegacion["secciones"] if s["id"] == id_entrada), None)
    if seccion is None or seccion.get("proximamente"):
        raise pr.ErrorDeProtocolo("`entrada` de site/navegacion.yaml nombra %r, que no es una "
                                  "seccion publicada." % id_entrada)
    return {"url": "%s/%s" % (PREFIJO, seccion["url"]), "titulo": seccion["titulo"]}


def href_de_rama(navegacion, id_rama):
    """La URL de la PORTADA de una rama (`ramas[].portada`: el id de la seccion que es su puerta
    de entrada), o None si la rama no declara portada. Una portada que no es una seccion de esa
    misma rama corta la corrida."""
    rama = next((r for r in navegacion["ramas"] if r["id"] == id_rama), None)
    if not rama or not rama.get("portada"):
        return None
    seccion = next((s for s in navegacion["secciones"]
                    if s["id"] == rama["portada"] and s["rama"] == id_rama), None)
    if seccion is None or seccion.get("proximamente"):
        raise pr.ErrorDeProtocolo("La portada de la rama %s (%r) no es una seccion publicada "
                                  "de esa rama en site/navegacion.yaml." % (id_rama,
                                                                            rama["portada"]))
    return "%s/%s" % (PREFIJO, seccion["url"])


def miga_de_tablero(seccion, spec):
    """El breadcrumb del tablero. Si el spec declara uno (el del mockup de JC), se sigue tramo
    por tramo: cada nivel linkea a SU nivel y los tramos entre llaves ("{cultivo}") quedan
    dinamicos, atados al selector de la pagina (los actualiza comun.js)."""
    # La PORTADA de la rama, si declara una (Ganaderia, AgroClima, SID). Sin portada el tramo
    # queda sin link: antes anclaba en la home (`#rama-agricultura`) y la home ya no existe, y
    # mandarlo a la portada del sitio seria el bug que marco JC -un nivel del breadcrumb tiene
    # que linkear a SU nivel y no a la home a secas-, asi que mejor texto suelto.
    rama_href = seccion.get("href_rama")
    declarado = spec.get("breadcrumb")
    if not declarado:
        return [{"texto": "Inicio", "href": INICIO},
                {"texto": seccion["ruta"][0], "href": rama_href},
                {"texto": seccion["titulo"], "href": None}]
    pasos = []
    for tramo in [t.strip() for t in declarado.split(" - ")]:
        if tramo == "Inicio":
            pasos.append({"texto": "Inicio", "href": INICIO})
        elif tramo.lower() == seccion["ruta"][0].lower():
            pasos.append({"texto": seccion["ruta"][0], "href": rama_href})
        elif tramo.lower() == seccion["titulo"].lower():
            # Su nivel es esta misma pagina en su estado por defecto. El TEXTO es el que
            # declara el spec ("Cultivos Extensivos", con las mayusculas del mockup): el
            # breadcrumb del tablero es literal (tercera tanda).
            pasos.append({"texto": tramo, "href": "%s/%s" % (PREFIJO, seccion["url"])})
        elif tramo.startswith("{") and tramo.endswith("}"):
            pasos.append({"texto": "", "dinamico": tramo[1:-1]})
        elif (tramo == (spec.get("paneles", {}).get("mapa", {})
                        .get("seleccion_departamento", {}) or {}).get("rotulo_provincia")):
            # "Provincia" deja de ser texto muerto: es el link de vuelta a los datos
            # provinciales cuando hay un departamento elegido (nota 2 de la hoja "Agri 1 Dto").
            # Con la provincia puesta no lleva a ningun lado y se dibuja como el tramo actual.
            pasos.append({"texto": tramo, "href": None, "accion": "provincia"})
        else:
            pasos.append({"texto": tramo, "href": None})
    return pasos


def menu_del_sitio(ctx, seccion_actual=None):
    """El menu lateral verde del Modelo 2 (site/navegacion.yaml, `menu_lateral`).

    Cada sector despliega sus secciones publicadas; un sector sin secciones se dibuja igual
    (el mockup de JC los lista todos) pero el template le pone "Proximamente" adentro, sin
    ningun link muerto. El sector de la pagina actual arranca desplegado.
    """
    ramas_declaradas = {r["id"]: r for r in ctx.navegacion["ramas"]}
    salida = []
    for entrada in ctx.navegacion["menu_lateral"]:
        if entrada["rama"] not in ramas_declaradas:
            raise pr.ErrorDeProtocolo(
                "menu_lateral nombra la rama %r, que no existe en site/navegacion.yaml"
                % entrada["rama"])
        # La PORTADA de la rama (`ramas[].portada`, Ganaderia) no es un renglon del menu: el
        # nombre del sector lleva a ella y a la vez lo despliega (pedido de la usuaria del
        # 16-oct-2026: "no me gusta que sea un boton dentro del menu desplegable").
        portada = ramas_declaradas[entrada["rama"]].get("portada")
        secciones, actual = [], False
        for seccion in ctx.navegacion["secciones"]:
            if seccion["rama"] != entrada["rama"]:
                continue
            es_actual = seccion_actual is not None and seccion["id"] == seccion_actual
            actual = actual or es_actual
            if seccion["id"] == portada:
                # La portada puede declarar sus PAGINAS como renglones del menu (`menu_paginas`,
                # AgroClima: una sola seccion con nueve hojas, 16-oct-2026, "cada seccion
                # ponela en el menu desplegable para un mas rapido acceso"). El `destino` es el
                # id del spec; la URL y el renglon actual los resuelve `escribir_pagina`.
                for item in seccion.get("menu_paginas") or []:
                    secciones.append({"titulo": item["titulo"], "url": None,
                                      "destino": item["destino"], "actual": False,
                                      "proximamente": False})
                continue
            # Una seccion ANUNCIADA (`proximamente`) se dibuja en el menu pero sin link: su
            # spec ya esta escrito y JC la tiene en su maqueta, pero todavia no hay datos para
            # generarle las paginas. Es la misma excepcion acotada a la regla de botones
            # muertos que ya usan las banderas de idioma y el sector sin secciones: el rotulo
            # esta, y al lado dice que todavia no.
            secciones.append({"titulo": seccion["titulo"], "url": seccion["url"],
                              "actual": es_actual,
                              "proximamente": bool(seccion.get("proximamente"))})
            # Una seccion que NO es la portada de su rama tambien puede poner paginas sueltas
            # en el menu, debajo de su propio renglon. Hace falta desde el 18-nov-2026, cuando
            # JC mando el Mapa Nacional de Cultivos a Agricultura ("El de cultivos VA EN
            # AGRICULTURA"): Agricultura tiene tres secciones y ninguna portada, asi que el
            # mapa no tenia por donde aparecer. La alternativa era inventarle una seccion
            # propia, y cada seccion exige su tablero-<seccion>.yaml: una portada de mas
            # delante del mapa, que el no pidio.
            for item in seccion.get("menu_paginas") or []:
                secciones.append({"titulo": item["titulo"], "url": None,
                                  "destino": item["destino"], "actual": False,
                                  "proximamente": False})
        salida.append({"id": entrada["rama"], "titulo": entrada["titulo"],
                       "href": href_de_rama(ctx.navegacion, entrada["rama"]),
                       "actual": actual, "secciones": secciones})
    return salida


def tiene_analisis(seccion):
    """Una seccion puede tener tablero y todavia no tener vistas de detalle.

    Es el caso de stock bovino: Francisco pidio el 5-ago-2026 construir solo el tablero. Sin
    vistas no se escribe `analisis.html` ni se dibuja su pestaña, porque una pestaña que abre
    una pagina vacia se lee como que algo se rompio.
    """
    return bool(seccion.get("grupos"))


def pestanias_de(seccion, actual):
    """Las dos entradas de una base: el tablero (portada) y la lista completa de vistas.

    Es la forma que toma la decision del 3-ago: el tablero pasa a ser lo primero que se ve y
    las vistas de detalle, que es lo que ya estaba construido, quedan un click mas abajo.
    Una seccion sin vistas de detalle muestra una sola pestaña.

    En cultivos el esquema tablero+analisis NO EXISTE MAS (tercera tanda del 10-ago:
    "OLVIDATE DEL ANÁLISIS COMPLETO... TE QUEDES CON LOS TABLEROS"): la seccion lo declara
    con `sin_pestanias` en site/navegacion.yaml y no se dibuja ninguna pestaña. Las otras
    secciones no cambian.
    """
    if seccion.get("sin_pestanias"):
        return []
    pestanias = [
        {"texto": "Tablero", "href": "%s/%s" % (PREFIJO, seccion["url"]),
         "actual": actual == "tablero"},
    ]
    if tiene_analisis(seccion):
        pestanias.append({"texto": "Análisis completo",
                          "href": "%s/%s/analisis" % (PREFIJO, seccion["url"]),
                          "actual": actual == "analisis"})
    return pestanias


# Lo que cada componente de src/tableros/paginas/ lee de una vista o de un tablero. El resto
# del diccionario (spec, combos...) es del build y no viaja a la pagina: los combos van aparte,
# en public/plataforma/data, y la pagina los baja en el navegador.
CAMPOS_VISTA = ("slug", "tipo", "titulo", "reservada", "motivo_reserva", "advertencias",
                "ruta_datos", "notas", "enlaces")
CAMPOS_ELEMENTO = ("titulo", "subtitulo", "pie", "nota", "clase", "advertencia", "precarga")


def vista_para_pagina(vista):
    datos = {campo: vista.get(campo) for campo in CAMPOS_VISTA}
    datos["elementos_default"] = [
        {campo: el.get(campo) for campo in CAMPOS_ELEMENTO if campo in el}
        for el in vista["elementos_default"]]
    return datos


# Disposiciones que sabe dibujar src/tableros/paginas/Tablero.tsx. El spec elige una en
# `paneles.disposicion`; sin declaracion queda la de siempre. Un valor que el componente no
# sepa dibujar es un error de protocolo: el build no publica una pagina que el sitio no puede
# armar.
# "columnas" (ganaderia, 12-oct-2026): bandas de DOS columnas que se apilan cada una a su
# ritmo -el mapa y los graficos a la izquierda, las tablas a la derecha-, como las hojas de
# JC. En la grilla de 12 cada fila tomaba el alto de su cuadro mas alto y debajo de una tabla
# corta quedaban hasta 570 px vacios. Ver Tablero.tsx (`bandasEnColumnas`).
DISPOSICIONES = ("mockup", "grilla-2x2", "columnas")


def disposicion_de(tablero):
    declarada = tablero["paneles"].get("disposicion") or "mockup"
    if declarada not in DISPOSICIONES:
        raise pr.ErrorDeProtocolo(
            "El tablero %s pide la disposicion %r, que el sitio no sabe dibujar. "
            "Disponibles: %s" % (tablero["slug"], declarada, ", ".join(DISPOSICIONES)))
    return declarada


# Como resuelve el ALTO un tablero. Lo decide el spec en `paneles.alto`; sin declaracion queda
# "una-pantalla", que es como se construyeron todos hasta el 30-sep-2026.
#
#   una-pantalla  tablero.js mide lo que sobra de la ventana y se lo fija al tablero, que
#                 reparte ese alto entre sus filas (clase `alto-fijo`). Entra entero sin
#                 scrollear, a costa de achicar cada cuadro.
#   fluye         cada cuadro se queda con el alto que necesita para leerse y la PAGINA
#                 scrollea. Lo pidio JC el 30-sep-2026 (acta en specs/fuentes/, punto 6:
#                 "graficos achatados por forzar todo en una pantalla -dos lineas chatas,
#                 anillo en miniatura-. Quiere que la pagina siga hacia abajo").
#
# Esto NO afecta al PDF: "Generar PDF" sigue armando la hoja A4 con el reparto de `alto-fijo`,
# que comun.js le pone al tablero mientras imprime y le saca al terminar. La hoja mide siempre
# lo mismo y ahi el tablero SI tiene que entrar entero.
# Los anchos que la grilla del tablero sabe dibujar: las doce columnas. El CSS define una
# regla por cada uno (`.tablero > [data-ancho="N"]`), y lo que no reconoce cae a `span 4`,
# asi que un valor fuera de esta lista se dibujaria mal en silencio.
ANCHOS_DE_PANEL = tuple(range(1, 13))

ALTOS_DE_TABLERO = ("una-pantalla", "fluye")

# Los altos con nombre de la caja de un mapa que se recorre (`alto_mapa` en `paneles.orden`).
# `pantalla`: el alto de la ventana menos la cabecera y el titulo del cuadro, con un piso
# (JC, 27-nov-2026, backlog 142). Los numeros estan en pivotal.css.j2, `[data-alto-mapa]`.
ALTOS_DE_MAPA = ("pantalla",)


def alto_de(tablero):
    declarado = tablero["paneles"].get("alto") or "una-pantalla"
    if declarado not in ALTOS_DE_TABLERO:
        raise pr.ErrorDeProtocolo(
            "El tablero %s pide el alto %r, que el sitio no sabe dibujar. Disponibles: %s"
            % (tablero["slug"], declarado, ", ".join(ALTOS_DE_TABLERO)))
    return declarado


def por_especie_url(por_especie, seccion):
    """La ruta de la primera pagina del SID de una especie (su portada de stocks)."""
    return next(propias[0][2] for s, propias in por_especie if s["id"] == seccion["id"])


def menu_departamentos(departamentos, url_base, en_la_pagina):
    """El menu lateral del SID: "Inicio" y los 27 departamentos (columna B de las hojas de JC).
    En una pagina de un departamento cada renglon es la MISMA pagina con otro departamento y el
    navegador lo cambia en el acto (`elegir`); en la portada lleva a la agricultura del
    departamento."""
    return [{"texto": nombre, "geo": geo, "elegir": en_la_pagina,
             "href": "%s?departamento=%s" % (url_base, geo)}
            for geo, nombre in departamentos]


def tablero_para_pagina(tablero):
    return {"slug": tablero["slug"], "titulo": tablero["titulo"],
            "ruta_datos": tablero["ruta_datos"],
            "disposicion": disposicion_de(tablero),
            "alto": alto_de(tablero),
            "tarjeta_contexto": bool(tablero["spec"].get("tarjeta_contexto")
                                     or tablero["spec"].get("tarjeta_datos")),
            # Cuantas tarjetas de indicador lleva la banda: las que declara el spec. La hoja
            # "GanBov IN" de JC no tiene ninguna (solo su encabezado con el icono).
            **({"kpis": len(tablero["spec"]["indicadores"])}
               if isinstance(tablero["spec"].get("indicadores"), list) else {}),
            # Lo declara el spec del tablero, NO el sitio: el mapa de pasturas y forrajes se
            # dibuja solo con un departamento elegido (hoja "Agri 3-b" de JC) y el de cultivos
            # extensivos esta siempre. Viaja como una clase del nodo del tablero.
            "mapa_por_departamento": bool(
                tablero["paneles"].get("mapa_solo_con_departamento")),
            # El SID siempre mira UN departamento: sin uno en la URL arranca en este (el primero
            # del menu, Aguirre, que es el que dibuja JC) y no hay "Provincia" a donde volver.
            "departamento_obligatorio": tablero.get("departamento_obligatorio")}


def escribir_sitio(ctx, vistas, tableros):
    entorno = entorno_jinja()
    escritor = Escritor(DIR_SITIO_WEB)
    fecha = fecha_de_la_entrega()
    theme = ctx.theme
    # StrictUndefined: la cascara (base.html) pide estas variables en TODAS las paginas. Se
    # declaran una sola vez aca en su version vacia; cada pagina pisa lo que necesita con
    # `pagina(...)`. Sin esto, agregar un `{% if %}` en la cascara rompe cuatro renders.
    comun = {"theme": theme, "fecha_datos": fecha, "filtros_periodo": [], "filtros_barra": [],
             "pestanias": [], "subtitulo_cabecera": None, "miga": None,
             "titulo_cabecera": theme["titulo_sitio"],
             "menu": menu_del_sitio(ctx), "con_menu": True,
             "clase_cuerpo": "", "botones_cabecera": [], "boton_proximamente": False,
             "paginas_de_seccion": [], "tira_de_secciones": [],
             "banderas_idioma": (banderas_idioma()
                                 if ctx.navegacion.get("cabecera_banderas_todas") else []),
             "menu_departamentos": [], "regresar_origen": None,
             "nombre_pagina": None,
             "base": PREFIJO, "inicio": INICIO}

    logo_pagina = dict(theme.get("logo_provincia") or {})
    if logo_pagina.get("archivo"):
        logo_pagina["archivo"] = PREFIJO + logo_pagina["archivo"]
    theme_pagina = {"titulo_sitio": theme["titulo_sitio"], "pie": theme["pie"],
                    "pie_tecnologia": theme["pie_tecnologia"], "logo_provincia": logo_pagina}

    def pagina(plantilla, **extra):
        # `terminos_datos` no es contenido de la pagina: son los terminos del glosario que ya
        # aparecieron en el JSON de DATOS de esta seccion (los titulos de cuadro, que cambian
        # con la seleccion). Se suman a los que se marcan aca para que el recuadro de
        # aclaraciones tenga las definiciones de todo lo que la pagina puede llegar a mostrar.
        terminos_datos = extra.pop("terminos_datos", ())
        datos = dict(comun)
        datos.update(extra)
        datos["plantilla"] = plantilla
        datos["theme"] = theme_pagina
        datos["glosario"] = anotar_glosario(datos, terminos_datos)
        return datos

    def escribir_pagina(ruta, datos):
        """Una pagina = un JSON en src/tableros/contenido/paginas/. La ruta es la URL sin el
        prefijo; las portadas de seccion son <seccion>/index."""
        # El menu sabe la seccion de la pagina, no la PAGINA: los renglones de `menu_paginas`
        # y el link de la portada de la rama se marcan aca, que es donde se sabe la URL.
        url_pagina = "%s/%s" % (PREFIJO, ruta[:-len("/index")] if ruta.endswith("/index")
                                else ruta)
        # Copia: el menu por defecto de `comun` lo comparten varias paginas.
        datos["menu"] = copy.deepcopy(datos.get("menu") or [])
        for sector in datos["menu"]:
            if sector.get("href"):
                sector["portada_actual"] = sector["href"] == url_pagina
            for renglon in sector["secciones"]:
                if renglon.get("destino"):
                    if renglon["destino"] not in url_de:
                        raise pr.ErrorDeProtocolo(
                            "`menu_paginas` de site/navegacion.yaml nombra %r, que no es una "
                            "pagina publicada." % renglon["destino"])
                    renglon["url"] = url_de[renglon["destino"]][len(PREFIJO) + 1:]
                    renglon["actual"] = url_de[renglon["destino"]] == url_pagina
                    del renglon["destino"]
        escritor.texto("src/tableros/contenido/paginas/%s.json" % ruta, json_determinista(datos))

    # CSS generado desde el theme
    css = entorno.get_template("pivotal.css.j2").render(
        theme=theme, c=theme["colores"], cromadas=cromadas_del_theme(theme),
        variacion=ctx.protocolo["tablas"]["colores_de_variacion"],
        sin_dato=ctx.colores.sin_dato)
    escritor.texto("src/tableros/estilos/pivotal.css", css)

    # Geometria (el JS de las paginas vive en src/tableros/cliente/, es codigo del sitio)
    escritor.copia(os.path.join(DIR_CONFIGS, "dims", "sde-departamentos.geojson"),
                   "public/plataforma/geo/sde-departamentos.geojson")
    escritor.copia(os.path.join(DIR_CONFIGS, "dims", "pais-provincias.geojson"),
                   "public/plataforma/geo/pais-provincias.geojson")

    # Logo provincial: si el theme referencia un asset (site/theme.yaml, logo_provincia.archivo,
    # ruta publica), se copia de site/assets/ al artefacto. Sin asset se dibuja el wordmark.
    archivo_logo = (theme.get("logo_provincia") or {}).get("archivo")
    if archivo_logo:
        relativa = archivo_logo.lstrip("/")
        origen_logo = os.path.join(DIR_ASSETS, relativa)
        if not os.path.exists(origen_logo):
            raise pr.ErrorDeProtocolo(
                "El theme referencia el logo %r pero no existe site/assets/%s."
                % (archivo_logo, relativa))
        escritor.copia(origen_logo, "public/plataforma/" + relativa)

    # Las banderas de idioma y los logos de los botones de cabecera (el del SID).
    imagenes_de_cabecera = set(BANDERAS_IDIOMA.values())
    for seccion_nav in ctx.navegacion["secciones"]:
        for boton in seccion_nav.get("botones_cabecera") or []:
            if boton.get("imagen"):
                imagenes_de_cabecera.add(boton["imagen"])
    for relativa in sorted(imagenes_de_cabecera):
        origen_imagen = os.path.join(DIR_ASSETS, relativa)
        if not os.path.exists(origen_imagen):
            raise pr.ErrorDeProtocolo("La cabecera pide site/assets/%s, que no existe."
                                      % relativa)
        escritor.copia(origen_imagen, "public/plataforma/" + relativa)

    # Las imagenes de los cuadros `imagen-*` (capturas de tableros de otros organismos).
    for relativa in imagenes_de_paneles(tableros):
        origen_imagen = os.path.join(DIR_ASSETS, relativa)
        if not os.path.exists(origen_imagen):
            raise pr.ErrorDeProtocolo("Un cuadro de imagen pide site/assets/%s, que no existe."
                                      % relativa)
        escritor.copia(origen_imagen, "public/plataforma/" + relativa)

    vistas_por_slug = {v["slug"]: v for v in vistas}
    # Las secciones que SE CONSTRUYEN. Una seccion `proximamente` esta declarada para que
    # aparezca en el menu y en la home, pero no tiene datos todavia: no se le arma el tablero
    # ni se le resuelven URLs, y pedirle un tablero cortaria el build.
    secciones = [s for s in ctx.navegacion["secciones"] if not s.get("proximamente")]
    url_de = {}
    for seccion in secciones:
        for grupo in seccion["grupos"]:
            for slug in grupo["vistas"]:
                url_de[slug] = "%s/%s/%s" % (PREFIJO, seccion["url"], slug)
        # `vistas_sueltas`: paginas publicadas en la seccion SIN listado de analisis (cultivos
        # desde la tercera tanda: 09-departamento-datos y la comparacion NOA, alcanzables solo
        # por los botones de cabecera y el click del mapa).
        for slug in seccion.get("vistas_sueltas") or []:
            url_de[slug] = "%s/%s/%s" % (PREFIJO, seccion["url"], slug)
    # Las PAGINAS de una seccion que no son su portada: un tablero cuyo spec declara
    # `pagina: <slug>` se publica en <seccion>/<slug> (ganaderia: "Estratos y UP",
    # "Movimientos", etc., la tira de paginas de cada especie). La tira los enlaza por el id
    # del spec, igual que a una vista suelta.
    for tab in tableros:
        if tab["spec"].get("pagina"):
            seccion = next(x for x in secciones if x["id"] == tab["seccion"])
            url_de[tab["slug"]] = "%s/%s/%s" % (PREFIJO, seccion["url"], tab["spec"]["pagina"])
        else:
            # La PORTADA de una seccion se publica en la URL de la seccion. La necesitan las
            # tarjetas de la portada de Ganaderia, que llevan a la pagina de stocks de cada
            # especie (que es la portada de su seccion) por el id de su spec.
            seccion = next((x for x in secciones if x["id"] == tab["seccion"]), None)
            if seccion is not None:
                url_de.setdefault(tab["slug"], "%s/%s" % (PREFIJO, seccion["url"]))
    for slug in ctx.navegacion["privadas"]["vistas"]:
        url_de[slug] = "%s/_privado/%s" % (PREFIJO, slug)
    # SID: las paginas de GANADERIA que tienen datos por departamento se publican tambien
    # ADENTRO del area del SID, ya en el departamento (hoja "SID Muestra Dto-xGanad": "EN
    # ESENCIA ES LO MISMO QUE SE VE EN GANADERIA PERO TRASLADADA A ESTA AREA DEL SID"). No se
    # arma ningun dato nuevo: la pagina del SID usa el MISMO JSON que la de Ganaderia, con la
    # cascara del SID y el departamento obligatorio. Las que no tienen capa departamental no se
    # publican en el SID ("no todos los datos existen a nivel departamental, por ende solo se
    # podran visualizar aquellos que cumplen esta condicion", texto de JC en "SID Ingreso").
    seccion_sid = next((x for x in secciones if x.get("ganaderia_por_departamento")), None)
    clones_sid = []
    if seccion_sid:
        cfg_sid = seccion_sid["ganaderia_por_departamento"]
        for tab in tableros:
            if not tab.get("capa_departamental") or tab["spec"].get("reservado"):
                continue
            sec = next((x for x in secciones if x["id"] == tab["seccion"]), None)
            if sec is None or sec.get("rama") != cfg_sid["rama"]:
                continue
            ruta_sid = "%s/%s" % (cfg_sid["url"], sec["url"].split("/")[-1])
            if tab["spec"].get("pagina"):
                ruta_sid += "/" + tab["spec"]["pagina"]
            url_de["sid:" + tab["slug"]] = "%s/%s" % (PREFIJO, ruta_sid)
            clones_sid.append((tab, sec, ruta_sid))
    # Una rama con PORTADA (`ramas[].portada` en site/navegacion.yaml: Ganaderia desde el
    # 15-oct-2026) lleva a ella desde el tramo de la rama en la miga y desde su titulo en la
    # home, en vez del ancla de la rama en la home.
    for seccion in ctx.navegacion["secciones"]:
        seccion["href_rama"] = href_de_rama(ctx.navegacion, seccion["rama"])

    def extras_de_seccion(seccion, portada=True):
        """Tema de cuerpo y botones de cabecera que declara la seccion (site/navegacion.yaml).

        Hoy solo cultivos los trae (segunda tanda del 10-ago: tema moderno + botones "Datos
        por Departamento" y "Santiago en el NOA" habilitados); el resto de las paginas sale
        con los defaults de `comun` y queda byte a byte como estaba (alcance solo-cultivos).
        Un boton cuya vista destino no esta publicada NO se dibuja: es la vuelta atras
        prevista si Francisco baja la comparacion NOA (backlog 11).
        """
        if not seccion:
            return {}
        extras = {}
        # La CROMADA del area (protocolo, formato_v1.cromada_por_area): Agricultura se ve
        # verde y Ganaderia marron, con la misma maqueta. Sale de la `rama` de la seccion, asi
        # que una seccion nueva hereda la cromada de su area sin declarar nada.
        # `tema_cuerpo` sigue existiendo para el caso raro de una seccion que quiera una clase
        # propia, y pisa a la cromada.
        clase = clase_de_cromada(theme, seccion.get("rama"))
        if seccion.get("tema_cuerpo"):
            clase = seccion["tema_cuerpo"]
        # `rama-<area>`: el gancho para que el CSS distinga un area sin colgar reglas de
        # `#tablero` (que son de TODO el sitio). Ganaderia no tiene cromada propia y hasta el
        # 12-oct-2026 no habia forma de nombrarla.
        clase = " ".join(c for c in (clase, "rama-%s" % seccion["rama"]) if c)
        if clase:
            extras["clase_cuerpo"] = clase
        # Banderas de idioma es/en/pt arriba a la derecha, donde estaba el titulo duplicado
        # (tercera tanda: "ahí iban las banderas de idiomas"; backlog 33, RESUELTA). Español
        # activa; ingles y portugues deshabilitadas con "Próximamente" (excepcion acotada a
        # la regla de botones muertos). Solo en las secciones que lo declaran (hoy cultivos).
        # El boton deshabilitado "Datos por Departamento" del mockup: lo dibujan las
        # secciones que lo declaran y nadie mas (ver Cascara.tsx).
        extras["boton_proximamente"] = bool(seccion.get("boton_proximamente"))
        # La tira de paginas de la seccion (banda del breadcrumb, a la derecha). Cada entrada
        # nombra una vista; la que no este publicada viaja con href nulo y se dibuja apagada,
        # que es la misma excepcion acotada a la regla de botones muertos de siempre.
        tira = []
        for entrada in seccion.get("paginas_de_seccion") or []:
            destino = entrada.get("vista")
            # `ancla` es una entrada que NO es otra pagina: lleva a un lugar de esta. Es como
            # JC enlaza "Metodología" en su Excel, y es lo correcto: la metodologia es de la
            # pagina que se esta mirando.
            # `primer_departamento`: la entrada lleva a ESTA misma pagina con un
            # departamento puesto. El cual lo decide el dato (el primero con dato de la capa
            # departamental) y no una lista escrita a mano, para que no quede apuntando a un
            # departamento que un dia deje de tener datos.
            if entrada.get("primer_departamento"):
                primero = next((sorted(tab["capa_departamental"])[0]
                                for tab in tableros
                                if tab["seccion"] == seccion["id"]
                                and tab.get("capa_departamental")), None)
                # El href va ABSOLUTO, al tablero de la seccion. Relativo ("?departamento=")
                # resolvia contra la pagina en la que estabas: desde la galeria de mapas
                # llevaba a `.../43-mapas-forrajeros?departamento=...`, que es la MISMA pagina
                # de mapas con un parametro que ignora. Parecia que la tira no andaba y que no
                # se podia salir de ahi.
                destino_tablero = "%s/%s" % (PREFIJO, seccion["url"])
                tira.append({"texto": entrada["texto"],
                             "href": ("%s?departamento=%s" % (destino_tablero, primero))
                                     if primero else None,
                             # El geo_id viaja aparte para que el navegador pueda elegirlo en
                             # el acto, sin recargar. El href queda igual, compartible.
                             "departamento": primero,
                             "actual": False})
                continue
            # `tablero: true` es la entrada que apunta a la PAGINA DE LA SECCION, o sea a
            # esta misma. Es la primera de la tira en las siete especies de ganaderia
            # ("Stocks" en bovinos): la pagina existe, asi que lleva su link y no el rotulo
            # apagado de "Próximamente", que prometeria algo que ya esta.
            if entrada.get("tablero"):
                tira.append({"texto": entrada["texto"],
                             "href": "%s/%s" % (PREFIJO, seccion["url"]),
                             "actual": False})
                continue
            if entrada.get("ancla"):
                tira.append({"texto": entrada["texto"],
                             "href": "#" + entrada["ancla"], "actual": False})
                continue
            tira.append({"texto": entrada["texto"],
                         "href": url_de.get(destino) if destino else None,
                         "actual": False})
        # "Regresar" (AgroClima, 14-oct-2026): JC lo dibuja a la derecha de la banda en las
        # ocho hojas internas de la rama y lleva a la portada. Va en el lugar de la tira de
        # paginas, y solo en las paginas que NO son la portada (en la portada no hay adonde
        # regresar dentro de la seccion).
        if seccion.get("regresar") and not portada:
            tira.append({"texto": seccion["regresar"],
                         "href": "%s/%s" % (PREFIJO, seccion["url"]), "actual": False})
        # `paginas_solo_internas` (SID): la tira Agricultura | Ganadería | General | Agroclima
        # es de las paginas de UN departamento; la portada no la dibuja (hoja "SID Ingreso").
        if tira and not (portada and seccion.get("paginas_solo_internas")):
            extras["paginas_de_seccion"] = tira
        # La tira de SECCIONES HERMANAS, arriba de la de paginas. Es la fila 6 de todas las
        # hojas de la maqueta de ganaderia: Bovinos | Bubalinos | Porcinos | Equinos | Ovinos
        # | Caprinos, siempre a la vista y con la especie actual marcada.
        #
        # Es la respuesta a la pregunta que hace el propio JC en la celda E62 de "GanBov IN"
        # ("analizar como seria el mejor regreso de las paginas internas a la principal"): el
        # regreso no es un boton aparte, es que las dos tiras nunca se van, asi que nunca te
        # fuiste del lugar y ademas se ve a donde mas se puede ir.
        #
        # La lista NO se escribe a mano: sale de las secciones de la misma rama, en el orden
        # en que estan declaradas. Una seccion `proximamente` figura apagada, igual que en el
        # menu lateral: el rotulo esta y al lado dice que todavia no.
        rama_cfg = next((r for r in (ctx.navegacion.get("ramas") or [])
                         if r.get("id") == seccion.get("rama")), None)
        if rama_cfg and rama_cfg.get("tira_de_secciones"):
            hermanas = []
            for otra in ctx.navegacion["secciones"]:
                if otra.get("rama") != seccion.get("rama"):
                    continue
                if otra.get("oculta"):
                    continue
                hermanas.append({
                    "texto": otra.get("titulo_corto") or otra["titulo"],
                    "href": None if otra.get("proximamente")
                            else "%s/%s" % (PREFIJO, otra["url"]),
                    "actual": otra["id"] == seccion["id"],
                })
            if len(hermanas) > 1:
                extras["tira_de_secciones"] = hermanas
        if seccion.get("cabecera_banderas"):
            extras["banderas_idioma"] = banderas_idioma()
        botones = []
        # Los botones de TODAS las secciones (`botones_cabecera_todas` en navegacion.yaml: el
        # logo del SID, 20-oct-2026) van despues de los propios; uno que la seccion ya declara
        # (mismo texto) no se repite.
        propios = seccion.get("botones_cabecera") or []
        textos_propios = {b["texto"] for b in propios}
        comunes = [b for b in ctx.navegacion.get("botones_cabecera_todas") or []
                   if b["texto"] not in textos_propios]
        for boton in list(propios) + comunes:
            # Un boton `proximamente` no lleva a ningun lado: se dibuja apagado con
            # "Próximamente" (la misma excepcion acotada a la regla de botones muertos que las
            # banderas). Con `imagen` el boton es un LOGO (el del SID, revision de JC del
            # 16-oct-2026: "CAMBIAR 'DATOS POR DEPARTAMENTO' POR EL LOGO DE SID").
            if boton.get("proximamente"):
                botones.append({"texto": boton["texto"], "href": None,
                                "imagen": ("%s/%s" % (PREFIJO, boton["imagen"])
                                           if boton.get("imagen") else None)})
                continue
            destino = boton["vista"]
            if destino not in url_de:
                raise pr.ErrorDeProtocolo(
                    "El boton de cabecera %r de la seccion %s apunta a %s, que no esta en "
                    "ninguna seccion de site/navegacion.yaml"
                    % (boton["texto"], seccion["id"], destino))
            vista_destino = vistas_por_slug.get(destino)
            if vista_destino is not None and not vista_destino["publicable"]:
                continue
            botones.append({"texto": boton["texto"], "href": url_de[destino],
                            "imagen": ("%s/%s" % (PREFIJO, boton["imagen"])
                                       if boton.get("imagen") else None),
                            # Un logo que lleva a la portada de su area (el SID) no arrastra
                            # los filtros de la pagina: son de otra cosa.
                            "sin_conservar": bool(boton.get("sin_conservar")),
                            # Y recuerda de donde se salio, para poder regresar (ver
                            # `regresar_al_origen`).
                            "recordar_origen": bool(boton.get("recordar_origen"))})
        if botones:
            extras["botones_cabecera"] = botones
        # "Regresar a <tablero>": las paginas de un area a la que se entra desde otras (el SID)
        # ofrecen volver a la pagina de la que se vino. El destino lo guarda el navegador al
        # apretar el logo; sin eso el link no se dibuja.
        if seccion.get("regresar_al_origen"):
            extras["regresar_origen"] = seccion["regresar_al_origen"]
        # Como se nombra esta pagina en el "Regresar a" del SID.
        extras["nombre_pagina"] = seccion["titulo"]
        return extras

    # Paginas de vista
    for vista in vistas:
        publicable = vista["publicable"]
        carpeta = None
        for seccion in secciones:
            for grupo in seccion["grupos"]:
                if vista["slug"] in grupo["vistas"]:
                    carpeta = seccion
            if vista["slug"] in (seccion.get("vistas_sueltas") or []):
                carpeta = seccion
        if not publicable:
            base_url = "_privado"
            miga = [{"texto": "Inicio", "href": INICIO},
                    {"texto": "Material reservado", "href": PREFIJO + "/_privado"},
                    {"texto": vista["titulo"], "href": None}]
            carpeta_datos = "public/plataforma/_privado/data"
            ruta_publica = PREFIJO + "/_privado/data"
        else:
            if carpeta is None:
                raise pr.ErrorDeProtocolo(
                    "La vista %s no esta ubicada en ninguna seccion de site/navegacion.yaml"
                    % vista["slug"])
            base_url = carpeta["url"]
            miga = [{"texto": "Inicio", "href": INICIO},
                    {"texto": carpeta["ruta"][0], "href": carpeta.get("href_rama")},
                    {"texto": carpeta["titulo"], "href": "%s/%s" % (PREFIJO, carpeta["url"])},
                    {"texto": vista["titulo"], "href": None}]
            carpeta_datos, ruta_publica = "public/plataforma/data", PREFIJO + "/data"
            # Un `breadcrumb` declarado en el spec de la vista es LITERAL, como el de los
            # tableros (las galerias de AgroClima: la celda L5 de cada hoja de JC).
            if vista["spec"].get("breadcrumb"):
                miga = miga_de_tablero(carpeta, vista["spec"])

        vista["reservada"] = not publicable
        # Los enlaces entre vistas solo se dibujan si el destino esta PUBLICADO: una vista
        # despublicada (estado no-publicada, tercera tanda) no genera pagina y linkearla
        # seria un link muerto. Se dropea el enlace, no se rompe la pagina.
        vista["enlaces"] = [{"texto": e["texto"],
                             "href": url_de[e["href"].replace(".html", "")]}
                            for e in vista["enlaces"]
                            if e["href"].replace(".html", "") in url_de]
        vista["ruta_datos"] = escribir_datos(escritor, vista, carpeta_datos, ruta_publica)
        periodo, barra, _ = repartir_filtros(vista["filtros"])
        extras = extras_de_seccion(carpeta if publicable else None, portada=False)
        # Cuarta tanda (boton_volver_provincia, declarado en el bloque `cabecera` del spec
        # de la vista): el boton de cabecera que NOMBRA la pagina actual pasa a decir
        # "Provincia" y VUELVE al tablero ("un boton que nombra la pagina en la que ya estas
        # no navega a ningun lado"). La regla es general: la declaran 09-departamento-datos
        # (boton_datos_por_departamento, el caso que marco Facu) y
        # 09-noa-participacion-provincia (boton_santiago_en_el_noa, mismo defecto). Conserva
        # cultivo y campaña: el link lleva data-conserva y comun.js arrastra la seleccion
        # vigente, incluidos los parametros que esta pagina no usa.
        if vista["spec"].get("cabecera"):
            extras["botones_cabecera"] = [
                dict(boton, texto="Provincia", href="%s/%s" % (PREFIJO, carpeta["url"]))
                if boton["href"] == url_de[vista["slug"]] else boton
                for boton in extras.get("botones_cabecera", [])]
        escribir_pagina("%s/%s" % (base_url, vista["slug"]), pagina(
            vista["template"].replace(".html", ""),
            vista=vista_para_pagina(vista), miga=miga,
            titulo_cabecera=vista["titulo"], subtitulo_cabecera=vista["subtitulo_pagina"],
            filtros_periodo=periodo, filtros_barra=barra,
            menu=menu_del_sitio(ctx, carpeta["id"] if carpeta else None),
            pestanias=pestanias_de(carpeta, "analisis") if carpeta else [],
            titulo_pestania="%s · %s" % (vista["titulo"], theme["titulo_sitio"]),
            **extras))

    # Tableros: son la PORTADA de cada seccion (index.html), no una pagina mas.
    # La PORTADA de cada seccion: el tablero sin `pagina`. Los que la declaran son paginas
    # internas de la seccion y no la reemplazan.
    tablero_de_seccion = {t["seccion"]: t for t in tableros if not t["spec"].get("pagina")}
    reservados = []
    # Las capas del IGN que nombra algun tablero: se copian a public/plataforma/geo/capas/.
    capas_a_copiar = set()
    solo_de_las_capas = {}     # {id_capa: (solo o None, tablero que lo pidio primero)}
    for tablero in tableros:
        seccion = next(s for s in secciones if s["id"] == tablero["seccion"])
        # Los DATOS de una pagina reservada van con ella a _privado/: si quedaran en data/ se
        # publicarian aunque la pagina no (scripts/tableros.mjs solo borra _privado).
        if tablero["spec"].get("reservado"):
            carpeta_tab, ruta_tab = "public/plataforma/_privado/data", PREFIJO + "/_privado/data"
        else:
            carpeta_tab, ruta_tab = "public/plataforma/data", PREFIJO + "/data"
        # La capa departamental se escribe ANTES que el payload: su indice viaja adentro
        # (`payload_json` lo lee de `tablero["indice_departamental"]`).
        if tablero.get("capa_informacion"):
            tablero["indice_informacion"] = escribir_capa_informacion(
                escritor, tablero, carpeta_tab, ruta_tab)
        if tablero.get("capa_departamental"):
            paneles_spec = tablero["spec"].get("paneles") or {}
            seleccion = ((paneles_spec.get("mapa") or paneles_spec.get("mapa--ubicacion") or {})
                         .get("seleccion_departamento") or {})
            tablero["indice_departamental"] = escribir_capa_departamental(
                escritor, tablero, carpeta_tab, ruta_tab, seleccion.get("miga"))
        tablero["capas_catalogo"] = catalogo_del_tablero(tablero)
        # Las tarjetas de la portada de AgroClima llevan el id de su pagina: aca, que ya se
        # sabe donde vive cada una, pasan a ser URL.
        resolver_tarjetas(tablero, url_de)
        # Archivos que el constructor GENERA ademas del JSON (la miniatura de las estaciones).
        for ruta_extra in sorted(tablero.get("archivos_extra") or {}):
            escritor.texto(ruta_extra, tablero["archivos_extra"][ruta_extra])
        # El `solo:` de cada capa (el ferrocarril operativo): el archivo publicado es UNO por
        # capa, asi que todos los tableros que la publican tienen que pedir el mismo recorte.
        # Si uno la quisiera entera y otro filtrada, alguno estaria mostrando algo que no pidio.
        solo_aca = solo_del_tablero(tablero)
        for id_capa in sorted((tablero["capas_catalogo"] or {}).get("capas") or {}):
            pedido = solo_aca.get(id_capa)
            if id_capa in solo_de_las_capas and solo_de_las_capas[id_capa][0] != pedido:
                raise pr.ErrorDeProtocolo(
                    "La capa %s se publica con `solo: %r` en %s y con `solo: %r` en %s: el "
                    "archivo publicado es uno solo, los dos tienen que pedir lo mismo."
                    % (id_capa, solo_de_las_capas[id_capa][0], solo_de_las_capas[id_capa][1],
                       pedido, tablero["slug"]))
            solo_de_las_capas[id_capa] = (pedido, tablero["slug"])
            capas_a_copiar.add(id_capa)
        tablero["ruta_datos"] = escribir_datos(escritor, tablero, carpeta_tab, ruta_tab)
        # El panel de precios del MCBA tiene su propio JSON, partido por especie: no viaja en
        # las combinaciones del tablero porque sus filtros son otros (ver
        # `construir_precios_mcba`).
        precios = (escribir_datos_precios(escritor, tablero, "public/plataforma/data",
                                          PREFIJO + "/data")
                   if tablero.get("precios") else None)
        periodo, barra, selector = repartir_filtros(tablero["filtros"])
        paneles = []
        for declarado in tablero["paneles"]["orden"]:
            # `detalle` es opcional: una seccion puede tener tablero y todavia no tener sus
            # vistas de detalle construidas (es el caso de stock bovino, que Francisco pidio
            # dejar en stand by el 5-ago-2026). Sin vista adonde ir, el panel no dibuja el
            # enlace; un "ver detalle" que no lleva a ningun lado es peor que no tenerlo.
            destino = declarado.get("detalle")
            if destino is not None and destino not in url_de:
                raise pr.ErrorDeProtocolo(
                    "El panel %s del tablero %s enlaza a la vista %s, que no esta en ninguna "
                    "seccion de site/navegacion.yaml"
                    % (declarado["id"], tablero["slug"], destino))
            # El ANCHO tiene que ser una de las doce columnas de la grilla. Se valida acá
            # porque el CSS, si no reconoce el valor, cae a `span 4` SIN AVISAR: un `ancho: 7`
            # se dibujaba de 4, la fila cerraba en 9 de 12 y quedaba un hueco de tres columnas
            # al costado. Un layout mal declarado tiene que cortar la corrida, no salir torcido.
            ancho = declarado.get("ancho")
            if ancho is not None and ancho not in ANCHOS_DE_PANEL:
                raise pr.ErrorDeProtocolo(
                    "El panel %s del tablero %s declara `ancho: %r`, que no es una de las doce "
                    "columnas de la grilla (%s)."
                    % (declarado["id"], tablero["slug"], ancho,
                       ", ".join(str(a) for a in ANCHOS_DE_PANEL)))
            definicion = tablero["paneles"][declarado["id"]]
            # `titulo` puede faltar: en el tablero de cultivos (mockup literal) el mapa y la
            # tabla de datos no llevan titulo de panel, y los titulos de los graficos son por
            # combinacion (los pinta tablero.js desde el JSON).
            panel = dict(declarado, titulo=definicion.get("titulo", ""),
                         detalle=url_de[destino] if destino else None)
            if definicion.get("forma") == "precios":
                # Panel con filtros PROPIOS y datos propios (precios del MCBA, base 8). Se
                # dibuja como cualquier otro panel del tablero, pero su cascara y sus controles
                # salen de aca y el dibujo lo hace `pintarPrecios` en tablero.js. Su cita de
                # fuente no es la del tablero: es la suya (MAGyP y no SENASA).
                panel["precios"] = precios
                panel["pie"] = precios["pie"]
                panel["subtitulo"] = definicion.get("subtitulo", "")
            # Pie de cuadro (maqueta "Agri 2", tercera vuelta): "Más información →" y
            # "Generar PDF" al pie de CADA panel, no en una tira de utilidades al final. Se
            # declara una sola vez en el spec y se le pega a todos los paneles de la grilla.
            #
            # Dos lugares para declararlas, y no es lo mismo:
            #   `paneles.acciones_de_cuadro`  las que llevan TODOS los cuadros de ese tablero
            #                                 ("Más información" y "Generar PDF" de la maqueta)
            #   `paneles.acciones_de_tablero` las que NO van en ningun cuadro: la tira suelta
            #                                 del pie de la hoja "Agri 1" (ver mas abajo)
            #   `paneles.<id>.acciones`       las de ESE cuadro y nada mas. Es por donde entra
            #                                 el "Zoom" (Francisco, 24-sep-2026): un cuadro sin
            #                                 grafico -una tabla- no tiene nada que ampliar y no
            #                                 lo declara. No se prende solo.
            # Las propias van DESPUES de las comunes: el "Zoom" queda al lado del "Generar PDF",
            # como en la maqueta de pasturas y forrajes de JC.
            # Cruzar datos: los dos controles que el zoom le pone a este cuadro, si su spec
            # se los habilita (ver `bloque_comparacion`). Van en el JSON de la PAGINA -no en
            # el de los datos- porque son cascara: las opciones son las del filtro y las
            # combinaciones ya estan en el payload de datos.
            panel["comparacion"] = bloque_comparacion(
                definicion, tablero["filtros"], declarado["id"], tablero["slug"])
            # Las capas del IGN que este mapa ofrece prender (opt-in del spec). Van en el JSON
            # de la PAGINA porque son cascara: el control "Capas" se dibuja en el servidor. Un
            # panel sin capas no lleva la clave y su HTML queda igual que siempre.
            capas = capas_del_panel(tablero, declarado["id"], definicion)
            if capas:
                panel["capas"] = capas
                # En la portada del IGN el control es la LEYENDA, siempre a la vista; sobre un
                # mapa de calor es un desplegable chico que no le quita lugar al mapa.
                panel["capas_modo"] = "lista" if declarado["id"] == "mapa-capas" else "desplegable"
                panel["capas_rotulo"] = catalogo_capas()["rotulo_control"]
                # El encabezado de la tarjeta de la leyenda ("Referencias"), cuando el panel
                # va con el cromo del visor de AgroClima (24-nov-2026). Lo escribe el spec: el
                # codigo no inventa texto de pantalla. Sin declarar, la tarjeta va sin
                # encabezado, que es como estaba.
                if definicion.get("leyenda_titulo"):
                    panel["leyenda_titulo"] = definicion["leyenda_titulo"]
                # `control_de_capas: false` (mapas del INTA, JC 27-nov-2026, backlog 143: "UN
                # MAPA POR CAPA"): la capa se dibuja siempre y su renglon de la leyenda va SIN
                # casilla, asi que no hay nada que prender encima ni nada que apagar. Una sola
                # capa y prendida: con dos, se estarian superponiendo capas sin control.
                if definicion.get("control_de_capas", True) is False:
                    if len(capas) != 1 or not capas[0]["prendida"]:
                        raise pr.ErrorDeProtocolo(
                            "El panel %s del tablero %s declara `control_de_capas: false`: "
                            "tiene que tener UNA sola capa y `prendida: true`."
                            % (declarado["id"], tablero["slug"]))
                    if definicion.get("compatibilidad_de_capas"):
                        raise pr.ErrorDeProtocolo(
                            "El panel %s del tablero %s no tiene control de capas y declara "
                            "`compatibilidad_de_capas`." % (declarado["id"], tablero["slug"]))
                    panel["capas_fijas"] = True
                elif definicion.get("control_de_capas", True) is not True:
                    raise pr.ErrorDeProtocolo(
                        "`control_de_capas` del panel %s de %s tiene que ser true o false."
                        % (declarado["id"], tablero["slug"]))
            # `alto_mapa` (JC, 27-nov-2026, backlog 142: "el mapa es muy chico"). Un valor con
            # nombre: el numero vive en el CSS (`[data-alto-mapa]`), no en cada spec.
            if "alto_mapa" in declarado:
                if declarado["alto_mapa"] not in ALTOS_DE_MAPA or not declarado.get("zoom") \
                        or declarado.get("visor"):
                    raise pr.ErrorDeProtocolo(
                        "El panel %s de %s declara `alto_mapa: %r`: se conoce %s, y solo en un "
                        "mapa con `zoom: true` sin `visor` (el visor tiene su propia caja)."
                        % (declarado["id"], tablero["slug"], declarado["alto_mapa"],
                           ", ".join(ALTOS_DE_MAPA)))
            comunes = tablero["paneles"].get("acciones_de_cuadro") or []
            propias = definicion.get("acciones") or []
            if comunes or propias:
                destinos = tablero["paneles"].get("destinos_de_mas_informacion") or {}
                # Que bloque del popup abre el "Más información" de ESTE cuadro.
                variantes = tablero["paneles"].get("variantes_de_mas_informacion") or {}
                variante = variantes.get(declarado["id"])

                def lleva_el_item(item, variante=variante, variantes=variantes):
                    """Si este cuadro dibuja este item del pie.

                    Cuando el tablero declara `variantes_de_mas_informacion`, el
                    "Más información" va SOLO en los cuadros que figuran ahi. En la hoja
                    "Agri 2" JC lo dibuja en los dos cuadros de abajo y en ninguno de los dos
                    de arriba, asi que a los de arriba no se les dibuja: no es un boton
                    deshabilitado, es un boton que no existe en la maqueta. La diferencia
                    importa -un "Próximamente" promete algo- y ademas evita el caso peor, que
                    es un boton apretable que no abre nada.
                    """
                    return item["id"] != "mas-informacion" or not variantes or variante

                panel["acciones"] = [
                    accion_de_cuadro(item, destinos.get(declarado["id"], {}).get(item["id"]),
                                     url_de, tablero["slug"], declarado["id"],
                                     variante if item["id"] == "mas-informacion" else None)
                    for item in list(comunes) + list(propias) if lleva_el_item(item)]
            paneles.append(panel)
        # La tira SUELTA del pie de la hoja "Agri 1": "Más información →" y "Generar PDF",
        # una debajo de la otra y alineadas a la derecha, abajo de la tabla de campañas. No
        # van adentro de ningun panel porque en la maqueta no hay ninguna caja alrededor: el
        # panel "UTILIDADES" que las contenia (y el de "Información relacionada") se sacaron
        # el 2-oct-2026 porque no estan en ninguna hoja de JC. Se arman con el mismo
        # `accion_de_cuadro` que el pie de los cuadros de la hoja "Agri 2": misma validacion
        # de la accion, mismo contrato para el sitio.
        acciones_tablero = [
            # `vista`: la accion es un link a otra pagina de la seccion (el boton "Matrices
            # Origen Destino (OD)" de la hoja "GanBov DTE").
            accion_de_cuadro(item, item.get("vista"), url_de, tablero["slug"],
                             "(pie del tablero)")
            for item in tablero["paneles"].get("acciones_de_tablero") or []]
        # Una pagina interna de la seccion se escribe en <seccion>/<pagina> y su miga suma un
        # tramo: el de la seccion pasa a ser el link de vuelta a la portada.
        nombre_pagina = tablero["spec"].get("pagina")
        miga = miga_de_tablero(seccion, tablero["spec"])
        # Un `breadcrumb` declarado es LITERAL y completo (13-oct-2026: la miga de cada hoja
        # de ganaderia es la celda N5 de JC, "Ganadería - Bovinos - Provincia - Movimientos
        # hacienda (DTE)", con el nombre largo de la pagina al final): no se le inserta nada.
        if nombre_pagina and not tablero["spec"].get("breadcrumb"):
            # El tramo de la pagina va justo DESPUES del de la seccion: "Bovinos - Movimientos
            # - Provincia - Dto X", no al final.
            tramo = {"texto": tablero["spec"].get("titulo_pagina") or tablero["titulo"],
                     "href": None}
            nueva = []
            for paso in miga:
                if paso.get("texto") == seccion["titulo"]:
                    nueva.append(dict(paso, href="%s/%s" % (PREFIJO, seccion["url"])))
                    nueva.append(tramo)
                else:
                    nueva.append(paso)
            miga = nueva if tramo in nueva else nueva + [tramo]
        # Una pagina RESERVADA (`reservado: true`: lo que va por provincia de destino y de
        # origen) se escribe en _privado/, no la enlaza nadie y no sale al sitio publicado
        # (scripts/tableros.mjs borra _privado). Figura en el indice del material reservado.
        ruta_pagina = "%s/%s" % (seccion["url"], nombre_pagina or "index")
        if tablero["spec"].get("reservado"):
            ruta_pagina = "_privado/%s" % tablero["slug"]
            reservados.append(tablero)
        extras = extras_de_seccion(seccion, portada=not nombre_pagina)
        if nombre_pagina:
            extras["nombre_pagina"] = "%s - %s" % (
                seccion["titulo"], tablero["spec"].get("titulo_pagina") or tablero["titulo"])
        # El menu lateral del SID son los departamentos. En una pagina de un departamento cada
        # renglon cambia el departamento de ESA pagina; en la portada, lleva a su agricultura.
        if tablero.get("departamentos_menu"):
            url_aqui = "%s/%s" % (PREFIJO, ruta_pagina[:-len("/index")]
                                  if ruta_pagina.endswith("/index") else ruta_pagina)
            extras["menu_departamentos"] = menu_departamentos(
                tablero["departamentos_menu"],
                url_aqui if tablero.get("capa_departamental")
                else url_de[seccion["menu_departamentos"]["lleva_a"]],
                bool(tablero.get("capa_departamental")))
        argumentos = dict(
            tablero=tablero_para_pagina(tablero), paneles=paneles,
            acciones_tablero=acciones_tablero,
            notas=tablero.get("notas") or [],
            terminos_datos=tablero.get("terminos") or (),
            miga=miga,
            filtros_panel=filtros_por_panel(tablero["filtros"]),
            titulo_cabecera=tablero["titulo"],
            subtitulo_cabecera=tablero["subtitulo_pagina"],
            filtros_periodo=periodo, filtros_barra=barra,
            filtro_selector=selector[0] if selector else None,
            menu=menu_del_sitio(ctx, seccion["id"]),
            pestanias=pestanias_de(seccion, "tablero"),
            titulo_pestania="%s · %s" % (tablero["titulo"], theme["titulo_sitio"]))
        # Lo que la pagina del SID de esta misma pagina de ganaderia reusa (ver mas abajo).
        tablero["_argumentos_pagina"] = argumentos
        escribir_pagina(ruta_pagina, pagina("tablero", **argumentos, **extras))

    # Las paginas de GANADERIA dentro del SID: la misma pagina con la cascara del SID, el
    # departamento obligatorio y dos tiras -las especies arriba y las paginas de la especie al
    # lado de la miga-, como en la hoja "SID Muestra Dto-xGanad" de JC. Solo las especies y
    # paginas con datos por departamento.
    if clones_sid:
        tablero_sid = next(t for t in tableros if t["seccion"] == seccion_sid["id"]
                           and t.get("departamentos_menu"))
        departamentos = tablero_sid["departamentos_menu"]
        url_portada_sid = url_de[seccion_sid["ganaderia_por_departamento"]["inicio"]]
        url_ganaderia_sid = url_de[seccion_sid["ganaderia_por_departamento"]["portada"]]
        por_especie = []
        for sec in secciones:
            propias = [c for c in clones_sid if c[1]["id"] == sec["id"]]
            if propias:
                # Primero la portada de la especie (su pagina de stocks), como en Ganaderia.
                propias.sort(key=lambda c: bool(c[0]["spec"].get("pagina")))
                por_especie.append((sec, propias))
        for tab, sec, ruta_sid in clones_sid:
            argumentos = copy.deepcopy(tab["_argumentos_pagina"])
            extras = extras_de_seccion(seccion_sid, portada=False)
            extras["tira_de_secciones"] = (
                [{"texto": "Todas las especies", "href": url_ganaderia_sid, "actual": False}]
                + [{"texto": s_esp["titulo"], "href": "%s/%s" % (PREFIJO, propias[0][2]),
                    "actual": s_esp["id"] == sec["id"]} for s_esp, propias in por_especie])
            tira = []
            for entrada in sec.get("paginas_de_seccion") or [{"texto": sec["titulo"],
                                                               "tablero": True}]:
                slug = (tablero_de_seccion[sec["id"]]["slug"] if entrada.get("tablero")
                        else entrada.get("vista"))
                href = url_de.get("sid:%s" % slug) if slug else None
                if href:
                    tira.append({"texto": entrada["texto"], "href": href,
                                 "actual": slug == tab["slug"]})
            extras["paginas_de_seccion"] = tira
            miga = [{"texto": "SID", "href": url_portada_sid},
                    {"texto": "", "dinamico": "departamento"},
                    {"texto": "Ganadería", "href": url_ganaderia_sid},
                    {"texto": sec["titulo"], "href": None}]
            if tab["spec"].get("pagina"):
                miga[-1]["href"] = "%s/%s" % (PREFIJO, por_especie_url(por_especie, sec))
                miga.append({"texto": tab["spec"].get("titulo_pagina") or tab["titulo"],
                             "href": None})
            argumentos["miga"] = miga
            argumentos["tablero"]["departamento_obligatorio"] = departamentos[0][0]
            argumentos["pestanias"] = []
            argumentos["menu"] = menu_del_sitio(ctx, seccion_sid["id"])
            argumentos["titulo_pestania"] = "SID · %s · %s" % (
                argumentos["titulo_pestania"].split(" · ")[0], theme["titulo_sitio"])
            extras["menu_departamentos"] = menu_departamentos(
                departamentos, "%s/%s" % (PREFIJO, ruta_sid), True)
            escribir_pagina(ruta_sid if tab["spec"].get("pagina") else ruta_sid + "/index",
                            pagina("tablero", **argumentos, **extras))

    # Lista completa de vistas de la seccion: lo que antes era la portada, ahora el "extra".
    for seccion in secciones:
        if seccion["id"] not in tablero_de_seccion:
            raise pr.ErrorDeProtocolo(
                "La seccion %s no tiene tablero. Desde el rediseño del 3-ago la portada de "
                "cada base es su tablero: falta el spec tablero-%s.yaml"
                % (seccion["id"], seccion["id"]))
        if not tiene_analisis(seccion):
            continue
        grupos = []
        for grupo in seccion["grupos"]:
            fichas = []
            for slug in grupo["vistas"]:
                vista = vistas_por_slug.get(slug)
                if not vista or not vista["publicable"]:
                    continue
                fichas.append({"archivo": slug, "titulo": vista["titulo"],
                               "subtitulo_pagina": vista["subtitulo_pagina"],
                               "tipo": vista["tipo"]})
            if fichas:
                grupos.append({"titulo": grupo["titulo"], "vistas": fichas})
        datos_seccion = {"titulo": seccion["titulo"], "bajada": limpiar(seccion["bajada"]),
                         "url": seccion["url"], "grupos": grupos}
        miga = [{"texto": "Inicio", "href": INICIO},
                {"texto": seccion["ruta"][0], "href": INICIO},
                {"texto": seccion["titulo"], "href": "%s/%s" % (PREFIJO, seccion["url"])},
                {"texto": "Análisis completo", "href": None}]
        escribir_pagina("%s/analisis" % seccion["url"], pagina(
            "seccion",
            seccion=datos_seccion, miga=miga,
            titulo_cabecera=seccion["titulo"], subtitulo_cabecera="Todas las vistas de la base",
            menu=menu_del_sitio(ctx, seccion["id"]),
            pestanias=pestanias_de(seccion, "analisis"),
            titulo_pestania="%s · %s" % (seccion["titulo"], theme["titulo_sitio"]),
            **extras_de_seccion(seccion)))

    # Indice del material reservado (no se enlaza desde ningun lado)
    privadas = ctx.navegacion["privadas"]
    fichas = []
    for slug in privadas["vistas"]:
        vista = vistas_por_slug.get(slug)
        if not vista:
            continue
        fichas.append({"archivo": slug, "titulo": vista["titulo"],
                       "subtitulo_pagina": vista["subtitulo_pagina"],
                       "tipo": vista["tipo"], "slug": slug})
    for tablero in reservados:
        fichas.append({"archivo": tablero["slug"],
                       "titulo": tablero["spec"].get("titulo_pagina") or tablero["titulo"],
                       "subtitulo_pagina": tablero["subtitulo_pagina"],
                       "tipo": "tablero", "slug": tablero["slug"]})
    escribir_pagina("_privado/index", pagina(
        "privado",
        privadas={"titulo": privadas["titulo"], "bajada": limpiar(privadas["bajada"]),
                  "vistas": fichas},
        miga=[{"texto": "Inicio", "href": INICIO},
              {"texto": "Material reservado", "href": None}],
        titulo_cabecera="Material reservado",
        subtitulo_cabecera="No se enlaza desde ninguna parte del sitio",
        titulo_pestania="Material reservado · %s" % theme["titulo_sitio"]))

    # La puerta de entrada a los tableros, para el boton de la portada. NO va en paginas/: ahi
    # cada JSON es una URL del sitio (src/tableros/contenido.ts lista la carpeta entera), asi
    # que un archivo que no es una pagina generaria una ruta rota.
    escritor.texto("src/tableros/contenido/entrada.json",
                   json_determinista(entrada_a_los_tableros(ctx.navegacion)))

    # Las capas de contexto, tal cual estan en configs/dims/<catalogo>/ (como el GeoJSON de los
    # departamentos). Solo las que nombra algun tablero.
    # Una capa con `solo:` se escribe YA FILTRADA: lo que se saca no viaja al navegador.
    for id_capa in sorted(capas_a_copiar):
        capa = catalogo_capas()["capas"][id_capa]
        solo = solo_de_las_capas[id_capa][0]
        if solo:
            escritor.texto("public" + capa["archivo"], geojson_filtrado(capa["origen"], solo))
        else:
            escritor.copia(capa["origen"], "public" + capa["archivo"])
        # La version sin recortar, para "Mostrar todo el pais". Se copia aunque el visitante
        # no apriete el boton: el artefacto lleva los archivos, el navegador los pide o no.
        if capa.get("origen_pais"):
            if solo:
                escritor.texto("public" + capa["archivo_pais"],
                               geojson_filtrado(capa["origen_pais"], solo))
            else:
                escritor.copia(capa["origen_pais"], "public" + capa["archivo_pais"])

    # Iconos: al deploy van SOLO los que el sitio usa (los referencio algun filtro, la tarjeta
    # de contexto o una accion del pie). El catalogo completo queda en site/assets/iconos/.
    copiar_iconos(escritor, theme)
    # Los mapas del Observatorio: se copian tal cual, como el logo y los iconos de JC. Son
    # assets, no datos: el sitio los publica y no los lee.
    carpetas_mapas = {v["mapas_a_copiar"] for v in vistas if v.get("mapas_a_copiar")}
    for carpeta in sorted(carpetas_mapas):
        origen = os.path.join(RAIZ, carpeta)
        for nombre in sorted(os.listdir(origen)):
            if nombre.lower().endswith(".png"):
                escritor.copia(os.path.join(origen, nombre),
                               "public/plataforma/mapas/" + nombre)
    # Las galerias de AgroClima: original y miniatura de cada mapa DENTRO de la ventana del
    # spec (los que quedaron afuera no se publican). Tal cual, sin leerlos.
    for vista in vistas:
        for origen, destino in vista.get("imagenes_a_copiar") or []:
            escritor.copia(origen, destino)

    return escritor


def escribir_asignacion_colores(ctx):
    """Deja escrita la asignacion de color por cultivo, para que sea auditable y estable."""
    lineas = [
        "# Color fijo por cultivo. GENERADO por pipeline/site_build.py, no editar a mano.",
        "#",
        "# El protocolo pide que, cuando el color distingue CATEGORIAS y no magnitudes, cada",
        "# cultivo tenga un color fijo asignado una sola vez y respetado en todas las vistas",
        "# (_comunes-base-9.uniformidad.regla_color_cultivo). La asignacion se hace en orden",
        "# alfabetico contra site/theme.yaml -> paleta_categorica, asi es la misma en cada build.",
        "#",
        "# Las escalas de INTENSIDAD de los mapas no salen de aca: las define el protocolo por",
        "# tipo de variable (superficie verde, produccion ocre, rendimiento azul).",
        "colores:",
    ]
    for cultivo in sorted(ctx.color_cultivo, key=pr.clave_alfabetica):
        lineas.append('  "%s": "%s"' % (cultivo, ctx.color_cultivo[cultivo]))
    return "\n".join(lineas) + "\n"


def escribir_colores_hacienda(ctx):
    """Lo mismo que colores-cultivo.yaml, para las categorias de hacienda.

    _comunes-base-85.uniformidad.regla_color_categoria: cada categoria (terneros, vacas,
    novillos...) tiene un color fijo asignado una sola vez y respetado en todas las vistas.
    """
    lineas = [
        "# Color fijo por categoria de hacienda. GENERADO por pipeline/site_build.py, no editar.",
        "#",
        "# Se asigna en orden alfabetico contra site/theme.yaml -> paleta_categorica, asi es la",
        "# misma en cada build. Las escalas de INTENSIDAD (mapa, matriz OD) no salen de aca: esas",
        "# las define el protocolo por tipo de variable (cabezas marron, documentos gris azulado).",
        "colores:",
    ]
    for categoria in sorted(ctx.color_categoria, key=pr.clave_alfabetica):
        lineas.append('  "%s": "%s"' % (categoria, ctx.color_categoria[categoria]))
    return "\n".join(lineas) + "\n"


# ===========================================================================
# main
# ===========================================================================
def main(args=None):
    parser = argparse.ArgumentParser(prog="pipeline.site")
    parser.add_argument("--hashes", action="store_true",
                        help="imprimir el sha256 de cada archivo generado")
    ns = parser.parse_args(args)

    # EL CATALOGO DE FUENTES GEOESPACIALES, antes de armar nada (ERS "Mapas y Contexto IA" v1.1,
    # seccion 5.1: "los bloqueos de publicacion de los RF6, RF15.1, RF15.2 y RF17.3 se
    # implementan como validaciones del pipeline que interrumpen la construccion del sitio, no
    # como controles de interfaz"). Material publicado sin atribucion escrita donde la licencia
    # la exige, publicado como descarga sin permiso de redistribucion, o una capa cruzada con
    # los departamentos sin la validacion del analista: cualquiera de esas cosas corta la
    # corrida aca y no llega al sitio.
    fuentes_geo.verificar_o_cortar(avisar=lambda t: print("[fuentes-geo] AVISO %s" % t))

    # LA BASE DE CONTEXTO, por el mismo criterio (ERS, RF7.1, RF29 y RF30). Aca se controla que
    # este bien declarada; que no se haya filtrado a lo publicado se controla AL FINAL, cuando
    # el sitio ya esta escrito y hay algo que mirar.
    _, avisos_corpus = corpus.verificar_o_cortar()
    for aviso in avisos_corpus:
        print("[corpus] AVISO %s" % aviso)

    con = duckdb.connect()
    hechos = Hechos(con)
    hacienda = hac.Hacienda(con)
    stock = stk.Stock(con)
    # Las DTV de hortalizas son TRES bases (56 batata, 57 cebolla, 75 papa) sobre un solo mart:
    # se leen juntas y los productos que entran los declara el spec de comunes de la familia
    # (el algodon vive en el mismo mart y NO entra: es cultivo extensivo).
    comunes_dtv = pr.cargar_comunes(ContextoVegetales.familia)
    vegetales = veg.Vegetales(
        con, [p["valor"] for p in comunes_dtv["parametros"]["productos"]])
    # Base 8: los precios mayoristas del MCBA, que alimentan UN panel del tablero de cultivos
    # intensivos (el cuarto grafico de la maqueta "Agri 2").
    precios_mcba = pc.Precios(con)
    # Base 43: los recursos forrajeros del Observatorio. Grano quincenal, seis bandas.
    forrajeras = forr.Forrajeras(con)
    ctx = Contexto(hechos)
    # Un contexto por base (o por FAMILIA de bases): no comparten hecho, ni grano temporal, ni
    # medidas, ni redondeo. La vista se construye con el contexto que dice su spec en `familia`
    # o, si no la declara, en `base`.
    # Las otras especies de ganaderia: un contexto por cada `_comunes-stock-<especie>.yaml`.
    # La clave es la familia que declara el spec del tablero (`familia: stock-porcinos`).
    especies = {}
    for archivo in sorted(os.listdir(pr.DIR_MODELOS)):
        if archivo.startswith("_comunes-stock-") and archivo.endswith(".yaml"):
            familia = archivo[len("_comunes-"):-len(".yaml")]
            especies[familia] = ContextoStockEspecie(con, familia)
        if archivo.startswith("_comunes-movimientos-") and archivo.endswith(".yaml"):
            familia = archivo[len("_comunes-"):-len(".yaml")]
            especies[familia] = ContextoMovimientos(con, familia)
        if archivo.startswith("_comunes-leche-") and archivo.endswith(".yaml"):
            familia = archivo[len("_comunes-"):-len(".yaml")]
            especies[familia] = ContextoLeche(con, familia)
        if archivo.startswith("_comunes-faena-") and archivo.endswith(".yaml"):
            familia = archivo[len("_comunes-"):-len(".yaml")]
            especies[familia] = ContextoFaena(con, familia)
        if archivo.startswith("_comunes-regimenes-") and archivo.endswith(".yaml"):
            familia = archivo[len("_comunes-"):-len(".yaml")]
            especies[familia] = ContextoRegimenes(con, familia)
        if archivo.startswith("_comunes-apicola") and archivo.endswith(".yaml"):
            familia = archivo[len("_comunes-"):-len(".yaml")]
            especies[familia] = ContextoApicola(con, familia)
    # Antes de cerrar la conexion: el contexto del IGN lee dim_geo.
    capas_ign = ContextoCapasIgn(con)
    # AgroClima: lee el mart de clima diario (base 111) y dim_geo.
    agroclima = ContextoAgroclima(con)
    # La portada de Ganaderia: suma el stock de cada especie desde sus marts.
    ganaderia_ingreso = ContextoGanaderiaIngreso(con)
    con.close()
    contextos = {9: ctx, 85: ContextoHacienda(hacienda), 48: ContextoStock(stock),
                 ContextoVegetales.familia: ContextoVegetales(vegetales, precios_mcba),
                 ContextoForrajeras.familia: ContextoForrajeras(forrajeras),
                 # General > Infraestructura y riesgo: las capas del IGN (no lee marts, salvo
                 # dim_geo para los nombres de los departamentos).
                 ContextoCapasIgn.familia: capas_ign,
                 ContextoAgroclima.familia: agroclima,
                 ContextoGanaderiaIngreso.familia: ganaderia_ingreso,
                 # El SID junta la agricultura de la base 9 y el stock de la portada de
                 # Ganaderia: no lee nada que no lean ya esas dos.
                 ContextoSid.familia: ContextoSid(ctx, ganaderia_ingreso), **especies}

    with open(os.path.join(DIR_SITE, "colores-cultivo.yaml"), "w", encoding="utf-8") as f:
        f.write(escribir_asignacion_colores(ctx))
    with open(os.path.join(DIR_SITE, "colores-categoria-hacienda.yaml"), "w",
              encoding="utf-8") as f:
        f.write(escribir_colores_hacienda(contextos[85]))

    specs = cargar_specs()
    # Los nombres de departamento que cada RAMA publica distinto que dim_geo ("LA BANDA" en
    # ganaderia): se aplican al contexto de cada spec de esa rama ANTES de armar nada, porque
    # los cuadros ordenan por el nombre que muestran.
    rama_de_seccion = {x["id"]: x["rama"] for x in ctx.navegacion["secciones"]}
    for spec in specs.values():
        rama = rama_de_seccion.get(spec.get("seccion"))
        clave = spec.get("familia") or spec.get("base")
        if rama and clave in contextos:
            renombrar_departamentos(contextos[clave],
                                    nombres_de_presentacion(ctx.navegacion, rama))
    vistas, tableros, omitidas, sin_unidad_en_subtitulo = [], [], [], {}
    for slug in sorted(specs):
        spec = specs[slug]
        # Tercera tanda del 10-ago-2026 (solo_tableros): las vistas despublicadas quedan como
        # REGISTRO de sus reglas y no generan pagina ni JSON. En cultivos las unicas paginas
        # son el tablero, 09-departamento-datos y 09-noa-participacion-provincia.
        if spec.get("estado") == "no-publicada":
            omitidas.append((slug, "spec en estado no-publicada (tercera tanda 10-ago: "
                                   "queda como registro, sin pagina propia)"))
            continue
        constructor_tablero = constructor_de_tablero(slug, spec)
        constructor = (CONSTRUCTORES.get(slug) or constructor_tablero
                       or constructor_de_vista(spec))
        if constructor is None:
            omitidas.append((slug, "no hay constructor para este spec"))
            continue
        clave_contexto = spec.get("familia") or spec.get("base")
        if clave_contexto not in contextos:
            raise pr.ErrorDeProtocolo(
                "El spec %s declara base/familia %r y no hay contexto para eso"
                % (slug, clave_contexto))
        ctx_vista = contextos[clave_contexto]
        if constructor_tablero:
            tablero = constructor(ctx_vista, spec)
            aplicar_reglas_del_spec(ctx_vista, tablero)
            anotar_abreviaturas(tablero)
            verificar_tablero(tablero)
            tableros.append(tablero)
            continue
        vista = constructor(ctx_vista, spec)
        aplicar_gate(vista)
        verificar_vista(ctx_vista, vista)
        for slug_vista, columnas in verificar_subtitulos(ctx_vista, vista):
            sin_unidad_en_subtitulo.setdefault(slug_vista, set()).update(columnas or ["(el cuadro no tiene unidad: son puestos)"])
        vistas.append(vista)

    limpiar_destino()
    escritor = escribir_sitio(ctx, vistas, tableros)

    publicadas = [v for v in vistas if v["publicable"]]
    reservadas = [v for v in vistas if not v["publicable"]]
    print("[site] %d tableros, %d vistas publicadas, %d reservadas en _privado/, %d omitidas"
          % (len(tableros), len(publicadas), len(reservadas), len(omitidas)))
    for tablero in tableros:
        print("[site]   TABLERO %-40s %4d combinaciones"
              % (tablero["slug"], len(tablero["combos"])))
    for vista in vistas:
        marca = "PRIVADA" if not vista["publicable"] else "       "
        print("[site]   %s %-40s %-18s %4d combinaciones"
              % (marca, vista["slug"], vista["tipo"], len(vista["combos"])))
    for slug, motivo in omitidas:
        print("[site]   OMITIDA %-40s %s" % (slug, motivo))
    for slug in sorted(sin_unidad_en_subtitulo):
        print("[site]   AVISO   %-40s cuadro sin unidad unica en el subtitulo: %s"
              % (slug, ", ".join(sorted(sin_unidad_en_subtitulo[slug]))))
    # RF29 y RF30: la base de informes de contexto es insumo de la SAAS y NO se expone en la
    # web publica. El material geoespacial SI va a los dos productos, asi que lo unico que
    # separa una cosa de la otra es esta regla, y una regla sin control se rompe en el primer
    # copiado de carpetas. Se controla con el sitio ya escrito.
    corpus.verificar_no_publicado()

    total = sum(1 for _ in escritor.escritos)
    print("[site] %d archivos escritos en el sitio (src/tableros y public/plataforma)" % total)
    if ns.hashes:
        for ruta, digest in escritor.escritos:
            print("[hash] %s  %s" % (digest, ruta))


if __name__ == "__main__":
    main(sys.argv[1:])
