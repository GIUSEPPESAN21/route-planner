import numpy as np
import pandas as pd
import pytest

import sys
import os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from solver import (
    solve_tsp_with_fallback, nearest_neighbor_solver, create_distance_matrix, haversine,
    assign_stops_to_vehicles, run_optimization,
)

def test_fallback_for_small_problem():
    dist_matrix = np.array([[0, 1], [1, 0]])
    ruta, dist = solve_tsp_with_fallback(dist_matrix, 42)
    assert len(ruta) == 2
    assert dist == 2.0 # 1 (0->1) + 1 (1->0)

def test_nearest_neighbor():
    dist_matrix = np.array([
        [0, 2, 9, 10],
        [1, 0, 6, 4],
        [15, 7, 0, 8],
        [6, 3, 12, 0]
    ])
    # Ruta NN desde 0: 0->1 (2) -> 1->3 (4) -> 3->2 (12) -> cierre 2->0 (15) = 33
    ruta, dist = nearest_neighbor_solver(dist_matrix)
    assert dist == 33
    assert ruta == [0, 1, 3, 2]

def test_create_distance_matrix_matches_haversine_and_matrix_properties():
    df = pd.DataFrame([
        {'id': 'depot', 'lat': 4.5, 'lon': -74.1},
        {'id': 'a', 'lat': 4.6, 'lon': -74.2},
        {'id': 'b', 'lat': 4.65, 'lon': -74.05},
    ])
    dist_matrix, ids = create_distance_matrix(df)
    assert ids == ['depot', 'a', 'b']
    # Zero diagonal
    assert np.allclose(np.diag(dist_matrix), 0.0)
    # Symmetric
    assert np.allclose(dist_matrix, dist_matrix.T)
    # Matches scalar haversine for each pair
    for i in range(len(df)):
        for j in range(len(df)):
            expected = haversine(df.iloc[i]['lat'], df.iloc[i]['lon'], df.iloc[j]['lat'], df.iloc[j]['lon'])
            assert dist_matrix[i, j] == pytest.approx(expected, abs=1e-9)

def test_solver_handles_nan_matrix_by_fallback():
    # Matriz de 3+ nodos para exceder el atajo num_nodos<=2 y ejercer el try/except real.
    dist_matrix = np.array([
        [0, 1, np.nan],
        [1, 0, 2],
        [3, 2, 0],
    ])
    # El solver avanzado debe fallar por el NaN y caer al fallback (Nearest Neighbor)
    # sin propagar ninguna excepción.
    ruta, dist = solve_tsp_with_fallback(dist_matrix, 42)
    assert len(ruta) == 3
    assert not np.isnan(dist)

def test_solver_falls_back_on_generic_exception(monkeypatch):
    dist_matrix = np.array([
        [0, 1, 4],
        [1, 0, 2],
        [4, 2, 0],
    ])

    def raise_runtime_error(*args, **kwargs):
        raise RuntimeError("fallo inesperado del solver avanzado")

    monkeypatch.setattr("solver.solve_tsp_simulated_annealing", raise_runtime_error)
    ruta, dist = solve_tsp_with_fallback(dist_matrix, 42)
    assert len(ruta) == 3
    assert not np.isnan(dist)

DEPOT = {'id': 'depot', 'lat': 4.5, 'lon': -74.1}

def test_assign_stops_reports_unassigned_when_demand_exceeds_fleet_capacity():
    vehiculos_df = pd.DataFrame([{'id': 'V1', 'capacidad': 10}])
    paradas_df = pd.DataFrame([
        {'id': 'A', 'lat': 4.51, 'lon': -74.11, 'demanda': 6},
        {'id': 'B', 'lat': 4.52, 'lon': -74.12, 'demanda': 6},
    ])
    asignaciones, no_asignadas = assign_stops_to_vehicles(paradas_df, vehiculos_df, DEPOT)

    todas_las_paradas_asignadas = [pid for ids in asignaciones.values() for pid in ids]
    todas_las_paradas_reportadas = [p['id'] for p in no_asignadas]
    # Ninguna parada desaparece: o queda asignada, o queda reportada como no asignada.
    assert set(todas_las_paradas_asignadas) | set(todas_las_paradas_reportadas) == {'A', 'B'}
    assert set(todas_las_paradas_asignadas) & set(todas_las_paradas_reportadas) == set()
    assert len(no_asignadas) == 1
    assert no_asignadas[0]['motivo']

def test_assign_stops_single_stop_exceeds_every_vehicle_capacity():
    vehiculos_df = pd.DataFrame([{'id': 'V1', 'capacidad': 5}, {'id': 'V2', 'capacidad': 8}])
    paradas_df = pd.DataFrame([
        {'id': 'BIG', 'lat': 4.51, 'lon': -74.11, 'demanda': 100},
        {'id': 'small', 'lat': 4.52, 'lon': -74.12, 'demanda': 3},
    ])
    asignaciones, no_asignadas = assign_stops_to_vehicles(paradas_df, vehiculos_df, DEPOT)

    reportadas = {p['id']: p['motivo'] for p in no_asignadas}
    assert 'BIG' in reportadas
    assert 'excede la capacidad' in reportadas['BIG']
    asignadas = [pid for ids in asignaciones.values() for pid in ids]
    assert 'small' in asignadas
    assert 'BIG' not in asignadas

def test_clarke_wright_respects_capacity_and_does_not_drop_stops():
    vehiculos_df = pd.DataFrame([{'id': 'V1', 'capacidad': 20}, {'id': 'V2', 'capacidad': 20}])
    paradas_df = pd.DataFrame([
        {'id': 'A', 'lat': 4.51, 'lon': -74.11, 'demanda': 5},
        {'id': 'B', 'lat': 4.52, 'lon': -74.12, 'demanda': 5},
        {'id': 'C', 'lat': 4.53, 'lon': -74.13, 'demanda': 5},
        {'id': 'D', 'lat': 4.54, 'lon': -74.14, 'demanda': 5},
    ])
    asignaciones, no_asignadas = assign_stops_to_vehicles(paradas_df, vehiculos_df, DEPOT)

    assert no_asignadas == []
    asignadas = sorted(pid for ids in asignaciones.values() for pid in ids)
    assert asignadas == ['A', 'B', 'C', 'D']
    # Cada vehículo respeta su capacidad.
    demandas = dict(zip(paradas_df['id'], paradas_df['demanda']))
    for v_id, stop_ids in asignaciones.items():
        capacidad = vehiculos_df.loc[vehiculos_df['id'] == v_id, 'capacidad'].iloc[0]
        assert sum(demandas[sid] for sid in stop_ids) <= capacidad

def test_run_optimization_reports_dropped_stops_without_losing_them():
    vehiculos_df = pd.DataFrame([{'id': 'Vehículo 1', 'capacidad': 10}])
    paradas_df = pd.DataFrame([
        {'id': 'depot', 'lat': 4.5, 'lon': -74.1, 'demanda': 0, 'is_depot': True},
        {'id': 'A', 'lat': 4.51, 'lon': -74.11, 'demanda': 6, 'is_depot': False},
        {'id': 'B', 'lat': 4.52, 'lon': -74.12, 'demanda': 6, 'is_depot': False},
    ])
    resultado = run_optimization(paradas_df, vehiculos_df, costo_km=1000.0, velocidad_kmh=60.0, random_seed=42)

    assert set(resultado.keys()) == {'rutas', 'paradas_no_asignadas', 'baseline'}
    assert len(resultado['paradas_no_asignadas']) == 1
    rutas_stops = [pid for r in resultado['rutas'] for pid in r['secuencia_paradas_ids']]
    assert len(rutas_stops) == 1
    assert set(rutas_stops) | {resultado['paradas_no_asignadas'][0]['id']} == {'A', 'B'}

def test_run_optimization_baseline_present_when_all_stops_fit():
    vehiculos_df = pd.DataFrame([{'id': 'Vehículo 1', 'capacidad': 50}])
    paradas_df = pd.DataFrame([
        {'id': 'depot', 'lat': 4.5, 'lon': -74.1, 'demanda': 0, 'is_depot': True},
        {'id': 'A', 'lat': 4.51, 'lon': -74.11, 'demanda': 6, 'is_depot': False},
        {'id': 'B', 'lat': 4.52, 'lon': -74.12, 'demanda': 6, 'is_depot': False},
    ])
    resultado = run_optimization(paradas_df, vehiculos_df, costo_km=1000.0, velocidad_kmh=60.0, random_seed=42)

    assert resultado['paradas_no_asignadas'] == []
    assert resultado['baseline']['distancia_km'] >= 0
    assert resultado['baseline']['costo_estimado'] >= 0
