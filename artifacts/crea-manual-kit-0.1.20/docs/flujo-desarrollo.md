# Desarrollo con el harness

1. Verifica el setup y el estado Git. Resuelve el origen y el destino en docs/proyecto.json.
2. Planner registra alcance, fuentes, permisos, criterios observables y pruebas. Presenta la propuesta y espera una nueva solicitud de Apply.
3. Developer implementa el alcance aprobado y unitarios con datos sintéticos para lógica aislable.
4. Tester genera evidencia del plan local y verifica su vigencia. Semgrep y mutación selectiva son diagnósticos adicionales cuando estén configurados.
5. Reviewer verifica cambios y recibos. Si se exige traspaso a Calidad, documenta escenarios pendientes en la plantilla entrega-calidad.md.
6. Solicita autorización explícita antes de Sync, Archive y publicación. Sigue [la guía Git](entrega-git.md). La revisión local no demuestra ejecución en Databricks.

Consulta [las opciones de arquitectura](perfil-medallon.md) para proyectos que separan capas, jobs y entrega de configuración.
