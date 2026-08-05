import numpy as np
import pandas as pd
import math
import random
from python_tsp.heuristics import solve_tsp_simulated_annealing
from utils import get_logger

logger = get_logger()

def haversine(lat1, lon1, lat2, lon2):
    R = 6371  # Radio de la Tierra en km
    lat1_rad, lon1_rad, lat2_rad, lon2_rad = map(math.radians, [lat1, lon1, lat2, lon2])
    dlon, dlat = lon2_rad - lon1_rad, lat2_rad - lat1_rad
    a = math.sin(dlat / 2)**2 + math.cos(lat1_rad) * math.cos(lat2_rad) * math.sin(dlon / 2)**2
    return R * 2 * math.asin(math.sqrt(a))

def haversine_vectorized(lat1, lon1, lat2, lon2):
    R = 6371  # Radio de la Tierra en km
    lat1_rad, lon1_rad, lat2_rad, lon2_rad = np.radians(lat1), np.radians(lon1), np.radians(lat2), np.radians(lon2)
    dlon, dlat = lon2_rad - lon1_rad, lat2_rad - lat1_rad
    a = np.sin(dlat / 2)**2 + np.cos(lat1_rad) * np.cos(lat2_rad) * np.sin(dlon / 2)**2
    a = np.clip(a, 0, 1)  # evita dominio inválido de arcsin por errores de redondeo
    return R * 2 * np.arcsin(np.sqrt(a))

def create_distance_matrix(paradas_df):
    ids = paradas_df['id'].tolist()
    lat = paradas_df['lat'].to_numpy(dtype=float)
    lon = paradas_df['lon'].to_numpy(dtype=float)
    dist_matrix = haversine_vectorized(lat[:, None], lon[:, None], lat[None, :], lon[None, :])
    np.fill_diagonal(dist_matrix, 0.0)
    return dist_matrix, ids

def nearest_neighbor_solver(dist_matrix):
    num_nodos = len(dist_matrix)
    if num_nodos == 0: return [], 0
    visitados, ruta, distancia_total = [False] * num_nodos, [0], 0
    visitados[0], actual = True, 0
    for _ in range(num_nodos - 1):
        siguiente, dist_min = -1, float('inf')
        for i in range(num_nodos):
            if not visitados[i] and dist_matrix[actual][i] < dist_min:
                dist_min, siguiente = dist_matrix[actual][i], i
        if siguiente != -1:
            ruta.append(siguiente)
            visitados[siguiente], distancia_total, actual = True, distancia_total + dist_min, siguiente
    distancia_total += dist_matrix[actual][0]
    return ruta, distancia_total

def solve_tsp_with_fallback(dist_matrix, random_seed):
    num_nodos = len(dist_matrix)
    if num_nodos <= 2:
        return list(range(num_nodos)), np.sum(dist_matrix) if num_nodos == 2 else 0
    
    np.random.seed(random_seed)
    random.seed(random_seed)

    try:
        logger.info(f"Intentando solver avanzado para {num_nodos} nodos...")
        if np.isnan(dist_matrix).any() or np.isinf(dist_matrix).any():
            raise ValueError("Matriz de distancia contiene NaN/Inf.")
        
        permutation, distance = solve_tsp_simulated_annealing(dist_matrix)
        
        logger.info("Solver avanzado completado con éxito.")
        return permutation, distance
    except Exception as e:
        logger.warning(f"Solver avanzado falló ({type(e).__name__}). Ejecutando fallback (Nearest Neighbor).")
        return nearest_neighbor_solver(dist_matrix)

def assign_stops_to_vehicles_nn(paradas_df, vehiculos_df, depot):
    """
    Heurística original: llena un vehículo a la vez con el vecino más cercano.
    Se conserva únicamente como comparador de referencia ("qué habría costado
    con el enfoque ingenuo") para mostrarle al usuario el ahorro logrado por
    `assign_stops_to_vehicles` (Clarke & Wright). No es la ruta de producción.
    """
    paradas_pendientes = paradas_df.copy().sort_values('demanda', ascending=False)
    asignaciones = {v_id: [] for v_id in vehiculos_df['id']}
    capacidad_restante = {row['id']: row['capacidad'] for _, row in vehiculos_df.iterrows()}
    for _, vehiculo in vehiculos_df.iterrows():
        vehiculo_id = vehiculo['id']
        last_pos = (depot['lat'], depot['lon'])
        while True:
            paradas_que_caben = paradas_pendientes[paradas_pendientes['demanda'] <= capacidad_restante[vehiculo_id]].copy()
            if paradas_que_caben.empty: break
            paradas_que_caben['dist_a_last'] = haversine_vectorized(
                last_pos[0], last_pos[1], paradas_que_caben['lat'].to_numpy(dtype=float), paradas_que_caben['lon'].to_numpy(dtype=float)
            )
            mejor_parada = paradas_que_caben.sort_values('dist_a_last').iloc[0]
            asignaciones[vehiculo_id].append(mejor_parada['id'])
            capacidad_restante[vehiculo_id] -= mejor_parada['demanda']
            paradas_pendientes = paradas_pendientes.drop(mejor_parada.name)
            last_pos = (mejor_parada['lat'], mejor_parada['lon'])
    return asignaciones

def _clarke_wright_routes(paradas_df, depot, capacidad_maxima):
    """
    Agrupa `paradas_df` en rutas usando el algoritmo de ahorros de Clarke &
    Wright: s(i,j) = d(depot,i) + d(depot,j) - d(i,j). Fusiona pares de rutas
    en orden descendente de ahorro mientras ambos nodos sigan siendo extremos
    de sus rutas y la demanda combinada no exceda `capacidad_maxima` (una cota
    superior; la asignación a un vehículo concreto se resuelve después).
    Devuelve una lista de rutas: [{'stops': [id, ...], 'demand': float}, ...].
    Determina solo la agrupación de paradas por vehículo, no el orden de
    visita final (ese lo sigue resolviendo el paso de TSP existente).
    """
    stop_ids = paradas_df['id'].tolist()
    demandas = dict(zip(paradas_df['id'], paradas_df['demanda']))

    nodos_df = pd.concat([
        pd.DataFrame([{'id': depot['id'], 'lat': depot['lat'], 'lon': depot['lon']}]),
        paradas_df[['id', 'lat', 'lon']]
    ], ignore_index=True)
    dist_matrix, ordered_ids = create_distance_matrix(nodos_df)
    idx_of = {node_id: i for i, node_id in enumerate(ordered_ids)}
    depot_idx = idx_of[depot['id']]

    savings = []
    for a in range(len(stop_ids)):
        for b in range(a + 1, len(stop_ids)):
            i, j = stop_ids[a], stop_ids[b]
            s_ij = (dist_matrix[depot_idx, idx_of[i]] + dist_matrix[depot_idx, idx_of[j]]
                    - dist_matrix[idx_of[i], idx_of[j]])
            savings.append((s_ij, i, j))
    savings.sort(key=lambda x: x[0], reverse=True)

    routes = [{'stops': [sid], 'demand': demandas[sid], 'ends': (sid, sid)} for sid in stop_ids]
    route_of = {sid: idx for idx, sid in enumerate(stop_ids)}

    for s_ij, i, j in savings:
        if s_ij <= 0:
            break
        ri, rj = route_of[i], route_of[j]
        if ri == rj:
            continue
        route_a, route_b = routes[ri], routes[rj]
        if route_a is None or route_b is None:
            continue
        if i not in route_a['ends'] or j not in route_b['ends']:
            continue
        merged_demand = route_a['demand'] + route_b['demand']
        if merged_demand > capacidad_maxima:
            continue

        a_seq = route_a['stops'] if route_a['stops'][-1] == i else list(reversed(route_a['stops']))
        b_seq = route_b['stops'] if route_b['stops'][0] == j else list(reversed(route_b['stops']))
        merged_stops = a_seq + b_seq

        routes[ri] = {
            'stops': merged_stops,
            'demand': merged_demand,
            'ends': (merged_stops[0], merged_stops[-1]),
        }
        routes[rj] = None
        for sid in merged_stops:
            route_of[sid] = ri

    return [r for r in routes if r is not None]

def assign_stops_to_vehicles(paradas_df, vehiculos_df, depot):
    """
    Agrupa las paradas de clientes en rutas (Clarke & Wright) y las asigna a
    vehículos respetando su capacidad individual.

    A diferencia de la heurística anterior, nunca descarta paradas en
    silencio: cualquier parada que no pueda asignarse (porque su demanda
    excede la capacidad de todo vehículo, o porque no queda capacidad de
    flota suficiente) se reporta explícitamente en `paradas_no_asignadas`.

    Returns:
        asignaciones: dict {vehiculo_id: [stop_id, ...]}
        paradas_no_asignadas: list[dict] con id/demanda/lat/lon/motivo.
    """
    vehiculos = vehiculos_df.to_dict('records')
    asignaciones = {v['id']: [] for v in vehiculos}
    paradas_no_asignadas = []

    if paradas_df.empty or not vehiculos:
        return asignaciones, paradas_no_asignadas

    capacidad_maxima = vehiculos_df['capacidad'].max()

    demasiado_grandes = paradas_df[paradas_df['demanda'] > capacidad_maxima]
    for _, row in demasiado_grandes.iterrows():
        paradas_no_asignadas.append({
            'id': row['id'], 'demanda': row['demanda'], 'lat': row['lat'], 'lon': row['lon'],
            'motivo': 'La demanda de la parada excede la capacidad del vehículo más grande de la flota.'
        })

    paradas_asignables = paradas_df[paradas_df['demanda'] <= capacidad_maxima]
    if paradas_asignables.empty:
        return asignaciones, paradas_no_asignadas

    grupos = _clarke_wright_routes(paradas_asignables, depot, capacidad_maxima)

    grupos_ordenados = sorted(grupos, key=lambda g: g['demand'], reverse=True)
    vehiculos_ordenados = sorted(vehiculos, key=lambda v: v['capacidad'], reverse=True)
    vehiculo_usado = [False] * len(vehiculos_ordenados)
    paradas_dict = {row['id']: row for _, row in paradas_asignables.iterrows()}

    for grupo in grupos_ordenados:
        asignado = False
        for idx, vehiculo in enumerate(vehiculos_ordenados):
            if vehiculo_usado[idx]:
                continue
            if vehiculo['capacidad'] >= grupo['demand']:
                asignaciones[vehiculo['id']] = grupo['stops']
                vehiculo_usado[idx] = True
                asignado = True
                break
        if not asignado:
            for stop_id in grupo['stops']:
                row = paradas_dict[stop_id]
                paradas_no_asignadas.append({
                    'id': row['id'], 'demanda': row['demanda'], 'lat': row['lat'], 'lon': row['lon'],
                    'motivo': 'No hay vehículos disponibles con capacidad suficiente para este grupo de paradas.'
                })

    return asignaciones, paradas_no_asignadas

def _compute_nn_baseline(paradas_df, paradas_clientes_df, vehiculos_df, depot, asignaciones_savings, costo_km):
    """
    Calcula la distancia/costo que habría generado la heurística ingenua
    original (vecino más cercano secuencial, `assign_stops_to_vehicles_nn`)
    sobre el MISMO conjunto de paradas que Clarke & Wright sí logró asignar,
    para mostrarle al usuario el ahorro real obtenido. Usa
    `nearest_neighbor_solver` (no el solver de recocido simulado) para
    mantener el costo de cómputo bajo: el objetivo es contrastar la calidad
    del agrupamiento, no re-optimizar dos veces por click.
    """
    stops_asignados_ids = [pid for ids in asignaciones_savings.values() for pid in ids]
    if not stops_asignados_ids:
        return {"distancia_km": 0.0, "costo_estimado": 0.0}

    paradas_comparables = paradas_clientes_df[paradas_clientes_df['id'].isin(stops_asignados_ids)]
    asignaciones_nn = assign_stops_to_vehicles_nn(paradas_comparables, vehiculos_df, depot)

    distancia_total = 0.0
    for vehiculo_id, parada_ids in asignaciones_nn.items():
        if not parada_ids:
            continue
        nodos_ruta_ids = [depot['id']] + parada_ids
        nodos_ruta_df = paradas_df[paradas_df['id'].isin(nodos_ruta_ids)].set_index('id').loc[nodos_ruta_ids].reset_index()
        dist_matrix, _ = create_distance_matrix(nodos_ruta_df)
        _, dist_km = nearest_neighbor_solver(dist_matrix)
        distancia_total += dist_km

    return {"distancia_km": float(distancia_total), "costo_estimado": float(distancia_total) * costo_km}

def run_optimization(paradas_df, vehiculos_df, costo_km, velocidad_kmh, random_seed, force_fallback=False):
    logger.info("Iniciando optimización de rutas.")
    depot = paradas_df[paradas_df['is_depot']].iloc[0].to_dict()
    paradas_clientes_df = paradas_df[~paradas_df['is_depot']]
    asignaciones, paradas_no_asignadas = assign_stops_to_vehicles(paradas_clientes_df, vehiculos_df, depot)

    if paradas_no_asignadas:
        ids_no_asignadas = [p['id'] for p in paradas_no_asignadas]
        logger.warning(
            f"{len(paradas_no_asignadas)} parada(s) no se pudieron asignar a ningún vehículo: "
            f"{ids_no_asignadas}. Aumenta la capacidad o el número de vehículos."
        )

    resultados = []
    for vehiculo_id, parada_ids in asignaciones.items():
        if not parada_ids: continue
        nodos_ruta_ids = [depot['id']] + parada_ids
        nodos_ruta_df = paradas_df[paradas_df['id'].isin(nodos_ruta_ids)].set_index('id').loc[nodos_ruta_ids].reset_index()
        dist_matrix, ordered_ids = create_distance_matrix(nodos_ruta_df)
        if force_fallback:
            logger.info(f"Forzando fallback para vehículo {vehiculo_id}.")
            permutation, dist_km = nearest_neighbor_solver(dist_matrix)
        else:
            permutation, dist_km = solve_tsp_with_fallback(dist_matrix, random_seed)
        nodos_ordenados = [ordered_ids[i] for i in permutation]
        start_idx = nodos_ordenados.index(depot['id'])
        secuencia_final_ids = nodos_ordenados[start_idx:] + nodos_ordenados[:start_idx]
        total_demanda = paradas_clientes_df[paradas_clientes_df['id'].isin(parada_ids)]['demanda'].sum()
        vehiculo_info = vehiculos_df[vehiculos_df['id'] == vehiculo_id].iloc[0]
        resultados.append({
            "vehiculo_id": vehiculo_id, "capacidad": int(vehiculo_info['capacidad']), "total_demanda": int(total_demanda),
            "capacidad_utilizada_pct": (total_demanda / vehiculo_info['capacidad']) * 100, "distancia_km": dist_km,
            "costo_estimado": dist_km * costo_km, "tiempo_estimado_h": dist_km / velocidad_kmh if velocidad_kmh > 0 else 0,
            "secuencia_paradas_ids": [pid for pid in secuencia_final_ids if pid != depot['id']]
        })
    baseline = _compute_nn_baseline(paradas_df, paradas_clientes_df, vehiculos_df, depot, asignaciones, costo_km)

    logger.info(f"Optimización finalizada. Se generaron {len(resultados)} rutas.")
    # --- LÍNEA CORREGIDA ---
    # Se cambia el split de '_' a ' ' para que coincida con el formato "Vehículo 1"
    return {
        "rutas": sorted(resultados, key=lambda x: int(x['vehiculo_id'].split(' ')[-1])),
        "paradas_no_asignadas": paradas_no_asignadas,
        "baseline": baseline,
    }
