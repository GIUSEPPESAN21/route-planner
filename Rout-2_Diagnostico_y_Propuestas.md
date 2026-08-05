# Rout Now (Rout-2) — Diagnóstico técnico y hoja de ruta hacia un solver de talla mundial

Análisis del repositorio tal como está hoy (`io_parser.py`, `solver.py`, `utils.py`, `streamlit_app.py`, `visualization.py`, `tests/`). No se modificó ningún archivo; este documento es solo el diagnóstico y las propuestas solicitadas.

## 1. Qué es el sistema hoy

Rout Now es una app Streamlit para VRP (Vehicle Routing Problem) capacitado con un solo depósito. El flujo actual es:

1. El usuario sube un CSV/XLSX/ODS con paradas (`io_parser.safe_read_table`).
2. Define el depósito haciendo clic en un mapa Folium.
3. Define número de vehículos y capacidad **uniforme** para todos.
4. `solver.run_optimization` hace el trabajo en dos fases desacopladas:
   - **Fase de asignación** (`assign_stops_to_vehicles`): reparte paradas a vehículos.
   - **Fase de ruteo** (`solve_tsp_with_fallback`): resuelve un TSP por vehículo con `python-tsp` (recocido simulado), con *fallback* a vecino más cercano.
5. Se visualiza en el mapa y se exporta a Excel/PDF.

Esta arquitectura de **"clusterizar primero, rutear después" (cluster-first, route-second)** es un enfoque válido y clásico en VRP, pero la implementación actual usa la versión más débil posible de cada fase. Ahí está la mayor parte del margen de mejora, y es donde center el análisis según pediste.

## 2. Hallazgos por módulo

### `io_parser.py`
- Lectura robusta de CSV/XLSX/ODS con detección de separador y normalización de columnas — bien resuelto.
- No hay geocodificación: si el usuario solo tiene direcciones (no lat/lon), la app no sirve. No hay validación de duplicados exactos de coordenadas (dos paradas en el mismo punto generan distancia 0, lo cual es válido pero vale la pena señalar en el log).
- No valida rangos de lat/lon (p. ej. lat fuera de [-90,90]) ni demanda negativa.

### `solver.py` (el núcleo, donde está el mayor impacto)
- `haversine()` calcula distancia en línea recta ("como vuela el pájaro"), no distancia real de la red vial. Es la limitación individual más importante del sistema — ver §3.1.
- `create_distance_matrix()` es un doble `for` en Python puro (`O(n²)` con llamadas Python, no vectorizado). Con cientos de paradas esto empieza a doler, sobre todo en Streamlit Community Cloud (1 core, sin autoscaling).
- `assign_stops_to_vehicles()` es un vecino-más-cercano *secuencial por vehículo*: llena completamente el vehículo 1 antes de tocar el vehículo 2. Es una heurística de asignación débil (ver §3.2) y además usa `DataFrame.apply()` fila por fila dentro de un `while True` — es decir, recalcula distancias con pandas `apply` en cada inserción, lo cual es notablemente lento comparado con operaciones vectorizadas de NumPy.
- **Bug de negocio silencioso**: si la demanda total supera la capacidad total de la flota (o una parada individual excede la capacidad de todo vehículo), `paradas_pendientes` queda con filas sin asignar al terminar el bucle, y esas paradas **desaparecen sin aviso** — no se rutean, no se reportan como error ni advertencia. Un sistema "de talla mundial" nunca debe perder una entrega silenciosamente.
- `solve_tsp_with_fallback()` solo captura `(StopIteration, ValueError)`. Cualquier otra excepción de `python-tsp` (p. ej. `IndexError`, timeouts internos) no cae al *fallback* y rompe la ejecución completa en vez de degradar con gracia.
- El TSP se resuelve **una ruta a la vez, de forma independiente**. Nunca se evalúa si mover una parada de un vehículo a otro reduciría el costo total — no hay optimización entre rutas (*inter-route optimization*), solo dentro de cada ruta.
- No hay control de presupuesto de tiempo/calidad: el recocido simulado de `python-tsp` corre con parámetros por defecto, sin límite de tiempo ni de iteraciones ajustable. En problemas grandes puede ser lento; en problemas pequeños probablemente itera de más sin necesidad.
- El semilla aleatoria (`random_seed`) se fija en `numpy` y `random`, pero no hay garantía de que cubra toda la aleatoriedad interna de `python-tsp` — la reproducibilidad exacta no está 100% garantizada.

### `utils.py`
- Simple y correcto: estado de sesión + logger hacia la UI. Sin problemas relevantes.

### `streamlit_app.py`
- La capacidad de vehículo es única para toda la flota (`capacidad_general`) — no se puede modelar una flota heterogénea (camiones grandes + furgonetas pequeñas, costos distintos por tipo).
- El costo por km y la velocidad son constantes globales; no varían por vehículo, ni por tramo, ni por hora del día.
- El parámetro `force_fallback` existe en `run_optimization` pero no está expuesto en la UI — no hay manera de que el usuario elija/entienda qué motor de optimización se usó.
- No hay ningún control para el usuario sobre el trade-off "rápido vs. óptimo" (p. ej. tiempo máximo de cómputo).

### `visualization.py`
- Buen manejo de export a Excel/PDF y mapas Folium. No calcula ni muestra ninguna métrica de calidad de la solución (p. ej. cuán lejos está de una cota inferior, % de ahorro vs. una heurística ingenua), lo cual sería valioso para que el usuario confíe en el resultado.

### `tests/`
- Cobertura mínima pero razonable para lo que existe (fallback, NN, columnas faltantes, sin depósito). Falta:
  - Test que verifique que **no se pierden paradas** cuando la demanda excede la capacidad de la flota (ahora mismo fallaría si se agregara, porque el bug del §2 existe).
  - Test de rendimiento/tamaño (matriz grande).
  - El `README.md` menciona CI con GitHub Actions, pero no hay carpeta `.github/workflows` en este repositorio — o no está incluida, o la promesa del README no se cumple actualmente.
  - Nota menor: existe una carpeta `tests/tests/` anidada (duplicada) — probablemente un descuido de reorganización.

## 3. El corazón del problema: los algoritmos

Esto es lo que pediste que profundizara. Los dos algoritmos que definen la calidad de cada ruta —**la matriz de distancias** y **el motor de optimización**— son hoy la versión más simple posible. Mejorarlos es lo que más impacto tiene en eficiencia, costo y "clase mundial".

### 3.1 Matriz de distancias: de línea recta a red vial real

**Problema:** Haversine mide distancia geodésica en línea recta. En una ciudad real, dos puntos a 2 km en línea recta pueden estar a 6 km por calles, con calles de un solo sentido, puentes, autopistas, etc. Todo el costo, tiempo y ruta calculados aguas abajo heredan este error — es la causa raíz de que las rutas "óptimas" en el mapa no coincidan con lo que un conductor realmente recorre.

**Propuesta:**
- Integrar un motor de matriz de distancias/tiempos basado en red vial real: **OSRM** o **Valhalla** (self-hosted, gratuitos, ideales si el objetivo es "más económico" — sin costo por consulta) u **OpenRouteService** / Google Distance Matrix / Mapbox (SaaS, con cuota gratuita limitada).
- Usar matrices **asimétricas** (d(i,j) ≠ d(j,i) por calles de un solo sentido) — Haversine es simétrica por construcción, lo cual ya es una simplificación incorrecta para ciudades.
- Cachear la matriz por sesión/depósito (evita recalcular si el usuario re-optimiza con los mismos puntos, solo cambiando parámetros de flota).
- Mantener Haversine como *fallback* automático si el servicio de ruteo no está disponible (coherente con la filosofía actual de "siempre entregar una solución").
- Ganancia esperada: reducción típica de 15–30% en el error de distancia/tiempo estimado vs. lo que realmente recorre el vehículo, lo que se traduce directamente en estimaciones de costo más confiables.

### 3.2 Construcción de rutas: de vecino-más-cercano secuencial a algoritmos probados de VRP

**Problema:** `assign_stops_to_vehicles` llena un vehículo a la vez, siempre tomando la parada más cercana a la posición actual. Esto es miope: el vehículo 1 puede "robarse" paradas que en una solución global convendría dejarle al vehículo 2, dejando a los vehículos siguientes con recorridos peores y más largos. Es un patrón conocido de generar flotas desbalanceadas.

**Propuesta — dos niveles:**

**Nivel 1 (mejora rápida, sin cambiar de librería):**
- Reemplazar la asignación secuencial por el **algoritmo de ahorros de Clarke & Wright (Savings Algorithm)**: calcula, para cada par de paradas (i, j), el "ahorro" `s(i,j) = d(depósito,i) + d(depósito,j) − d(i,j)` de fusionarlas en una misma ruta, y va fusionando rutas en orden descendente de ahorro respetando capacidad. Es el estándar de facto para construir soluciones iniciales de VRP capacitado, y produce resultados sensiblemente mejores que vecino-más-cercano con una complejidad similar.
- Después de construir cada ruta (con Savings o con el TSP actual), aplicar **mejora local 2-opt / Or-opt** para eliminar cruces de trayectoria dentro de la ruta (`python-tsp` ya trae `solve_tsp_local_search`, se podría encadenar como pulido posterior al recocido simulado).
- Añadir movimientos **entre rutas** (*inter-route*): *relocate* (mover una parada de una ruta a otra), *exchange* (intercambiar dos paradas entre rutas), *2-opt\** (cruzar segmentos entre dos rutas). Esto es lo que hoy falta por completo: ninguna parada puede "cambiarse" de vehículo una vez asignada.

**Nivel 2 (la mejora estructural con mayor retorno — recomendado como objetivo estratégico):**
- Migrar el motor de optimización a **Google OR-Tools (Routing Library)**. Es la referencia de la industria para VRP y resolvería de una sola vez casi todos los huecos algorítmicos identificados:
  - Optimiza **asignación + ruteo conjuntamente** (no en dos fases desacopladas), con estrategias de primera solución (`PATH_CHEAPEST_ARC`, `SAVINGS`, `CHRISTOFIDES`) y metaheurística de mejora (**Guided Local Search**) con operadores 2-opt, Or-opt, relocate, exchange, cross-exchange — incluyendo movimientos entre rutas.
  - Soporta de forma nativa: capacidad por vehículo, **flota heterogénea** (capacidades y costos distintos por vehículo), **ventanas de tiempo** (VRPTW), múltiples depósitos, restricciones de duración máxima de ruta/jornada laboral, y minimización explícita del **número de vehículos usados** como objetivo (ver §4).
  - Permite fijar un **límite de tiempo de cómputo** (`solver.time_limit`), algo que hoy no existe y es crítico en Streamlit Cloud para no agotar recursos.
  - Es la opción "más económica" en el sentido de esfuerzo de desarrollo: es una librería madura, gratuita, con bindings de Python, en vez de mantener heurísticas caseras.

### 3.3 Metaheurísticas avanzadas (para el salto a "talla mundial")

Una vez con OR-Tools (o incluso sin él) como base, el siguiente nivel de sofisticación —el que usan los solvers comerciales líderes (Routific, Onfleet, LogiNext, Wise Systems)— es:

- **Large Neighborhood Search (LNS) / Adaptive LNS**: destruye una porción de la solución (retira varias paradas de sus rutas) y las reinserta con una heurística voraz o aleatoria, aceptando el resultado si mejora. Es el estado del arte para VRP a gran escala y lo que usa OR-Tools internamente cuando se activa `GUIDED_LOCAL_SEARCH` con `time_limit` amplio.
- **Tabu Search / Simulated Annealing a nivel de flota completa** (no solo por ruta individual, como hoy), para escapar de óptimos locales del *reparto* de paradas entre vehículos, no solo del orden dentro de una ruta.
- Para problemas muy grandes (miles de paradas): indexado espacial (**KD-Tree / BallTree** de `scipy`/`sklearn`) para acotar la búsqueda de vecinos candidatos en lugar de comparar contra todos los nodos — pasa de O(n²) a O(n log n) en la construcción de vecindarios.

### 3.4 Variantes de VRP a soportar (hoy el modelo es demasiado simple)

Ninguna de estas existe actualmente y son estándar en soluciones "de talla mundial":

- **VRPTW (ventanas de tiempo)**: cada parada con una franja horaria de entrega válida.
- **Multi-depósito (MDVRP)**: más de un punto de partida/regreso.
- **Flota heterogénea**: vehículos con capacidad, costo por km, velocidad y costo fijo distintos.
- **Restricción de jornada/duración máxima de ruta**: hoy una ruta puede salir arbitrariamente larga en tiempo aunque la capacidad esté bien.
- **Pickup & delivery**: recogidas y entregas combinadas (útil si el negocio no es solo distribución de salida).
- **Ruteo de vehículos eléctricos (EVRP)**: autonomía de batería y paradas de recarga — ver innovación en §5.

### 3.5 Rendimiento y control del cómputo

- Vectorizar `create_distance_matrix` con NumPy (broadcasting) o `scipy.spatial.distance.cdist` con métrica haversine — mismo resultado, órdenes de magnitud más rápido para n grande.
- Eliminar el `DataFrame.apply()` fila por fila en `assign_stops_to_vehicles` — es el punto más lento del código actual en problemas medianos/grandes.
- Paralelizar la resolución de TSP por vehículo (hoy es un `for` secuencial y cada ruta es independiente — paralelismo trivial con `multiprocessing` o `concurrent.futures`).
- Exponer al usuario un control simple de "rápido / equilibrado / exhaustivo" que traduzca a un `time_limit` o número de iteraciones — hoy no existe ningún control de ese trade-off.
- Definir explícitamente qué pasa con datasets grandes (¿cuál es el límite razonable de paradas para que la app siga respondiendo en Streamlit Cloud?) y documentarlo/testearlo.

## 4. Propuestas para hacerlo "mucho más económico"

- **Minimizar el número de vehículos usados como objetivo primario**, no como parámetro fijo que el usuario adivina. Hoy el usuario elige "3 vehículos" a ciegas; el sistema debería sugerir el mínimo de vehículos necesario (cota inferior = demanda total / capacidad, redondeada hacia arriba) y optimizar desde ahí, porque el costo fijo por vehículo/conductor suele pesar más que el costo variable por km en flotas reales.
- **Modelo de costos multi-componente**: costo fijo por ruta/vehículo (salario, depreciación) + costo variable por km + costo por hora de conductor, en vez de un solo `costo_km` global. Esto cambia qué solución es realmente "más barata" (a veces conviene una ruta más larga en km pero con un vehículo menos).
- **Costo dependiente de la carga**: el consumo de combustible sube con el peso transportado; un modelo simple costo = base + factor·carga acerca la estimación a la realidad.
- Reportar, junto al resultado, **cuánto se habría gastado con la heurística ingenua (NN)** para que el usuario vea el ahorro real logrado por el optimizador — hoy no hay ninguna métrica de "cuánto mejoramos".

## 5. Propuestas de innovación

- **Ruteo de vehículos eléctricos (EVRP)**: autonomía por batería y ubicación de estaciones de carga — diferenciador de sostenibilidad con demanda creciente.
- **Huella de carbono**: reportar CO₂ estimado por ruta (cálculo directo a partir de distancia real de red vial, no de línea recta) — encaja bien con reportes ESG.
- **Re-optimización dinámica / online VRP**: permitir insertar una nueva parada "de último momento" y recalcular solo lo necesario (LNS es ideal para esto: reoptimización incremental sin resolver todo desde cero).
- **Geocodificación integrada**: aceptar direcciones de texto además de lat/lon (usando Nominatim/OSM, gratuito) — baja la barrera de entrada para usuarios sin coordenadas.
- **Comparador de escenarios**: correr dos configuraciones (p. ej. 3 vs. 4 vehículos, o con/sin ventanas de tiempo) y comparar costo/tiempo lado a lado.
- **Panel de métricas de calidad de solución**: gap estimado vs. cota inferior, % de utilización de capacidad por vehículo, balance de carga entre rutas.
- **API programática** (además de la UI Streamlit) para integrarse con un ERP/WMS — abre la puerta a que la herramienta deje de ser solo una demo interactiva.

## 6. Bugs y riesgos a corregir (independiente de la modernización algorítmica)

1. **Paradas sin asignar se pierden silenciosamente** cuando la demanda excede la capacidad total de la flota — debe convertirse en una advertencia visible en la UI, listando qué paradas quedaron sin rutear.
2. `solve_tsp_with_fallback` solo atrapa `StopIteration`/`ValueError` — ampliar el manejo de excepciones para que **cualquier** falla del solver avanzado caiga al *fallback* en vez de romper la app.
3. Discrepancia entre el `README.md` (dice que hay CI con GitHub Actions en cada push) y el repositorio actual (no se encontró `.github/workflows`).
4. Carpeta de tests duplicada (`tests/tests/`) — limpieza menor de organización.
5. No hay validación de rangos de lat/lon ni de demanda negativa en `io_parser.py`.

## 7. Hoja de ruta priorizada

**Quick wins (alto impacto, bajo esfuerzo):**
1. Arreglar el bug de paradas no asignadas (§6.1) — es un riesgo de negocio, no solo de código.
2. Vectorizar la matriz de distancias y eliminar el `apply()` en la asignación (§3.5).
3. Ampliar el manejo de excepciones del *fallback* (§6.2).
4. Reemplazar la asignación secuencial por **Clarke & Wright Savings** + pulido 2-opt (§3.2, Nivel 1).
5. Mostrar en la UI cuánto se ahorró vs. la heurística ingenua (§4).

**Mediano plazo (el salto de calidad real):**
6. Migrar el motor de optimización a **Google OR-Tools Routing** con `time_limit` configurable y minimización del número de vehículos como objetivo (§3.2 Nivel 2, §4).
7. Integrar distancias/tiempos de **red vial real** (OSRM/Valhalla) en vez de Haversine (§3.1).
8. Soportar **flota heterogénea** y **ventanas de tiempo** (§3.4).
9. Exponer control de "rápido/equilibrado/exhaustivo" al usuario (§3.5).

**Largo plazo / diferenciación ("talla mundial"):**
10. Multi-depósito, LNS/ALNS para reoptimización dinámica (§3.3, §5).
11. EVRP y reporte de huella de carbono (§5).
12. API programática + comparador de escenarios + panel de métricas de calidad de solución (§5).

---

*Este documento es solo diagnóstico: no se realizó ningún cambio de código. Cuando quieras, avanzamos con la implementación empezando por los "quick wins".*
