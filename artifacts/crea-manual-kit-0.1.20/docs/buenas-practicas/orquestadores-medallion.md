# Orquestación de Databricks

Documenta el grafo de dependencias, parámetros y responsables. Valida referencias a notebooks, tareas faltantes y ciclos antes de ejecutar.
Separa transformación y coordinación. Si se comparte estado entre tareas, explica su alcance y exige cómputo compatible.
Define reintentos solo para operaciones idempotentes. Registra errores y propágalos al job. No registres filas sensibles ni credenciales.
Justifica límites de tiempo y concurrencia. Los nombres, directorios y capas dependen del proyecto.
