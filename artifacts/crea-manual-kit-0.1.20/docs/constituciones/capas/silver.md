# Contrato Silver personalizable

Estado: template
Revisión: 1

Completar con el responsable antes de activar. No se supone una PK, deduplicación universal,
normalización o retención real del cliente.

| Decisión necesaria | Qué precisar y qué evidencia conservar |
| --- | --- |
| Propósito | Datos depurados/intercambiados y consumidores; criterios funcionales explícitos. |
| Granularidad | Unidad resultante y cardinalidad; casos sintéticos de unicidad. |
| Transformaciones permitidas | Normalización, tipado y enriquecimientos autorizados, sin inventar negocio. |
| Identidad | Claves y reglas reales para duplicados/nulos; pruebas de preservación de identidad. |
| Errores | Tipos inválidos, referencias faltantes y tratamiento aprobado; resultados observables. |
| Conservación | Historización, reejecución, borrados y conservación conforme a política real. |

Convertir decisiones en reglas `PROY-SILVER-...` con condición, obligación, fundamento,
evidencia, modo de comprobación y excepciones. En una HU Silver/Spark solo se seleccionan
Silver, Spark y comunes pertinentes. Gold y otras capacidades no se cargan automáticamente.


## Criterios propuestos para adoptar durante el setup

Define grano, claves, tipos y normalización. Explica cómo se resuelven duplicados y empates, nulos y bajas. Documenta reglas de negocio, rechazos y reconciliación de conteos. No infieras borrados por ausencia en incrementos. Prueba la idempotencia de cargas Delta y los límites temporales.


### S-048

Comprobación: review

Para cargas Delta define si corresponde carga inicial, completa o incremental. Especifica claves, marcas por fuente, empates, nulos, retrasos y recálculo de grupos afectados. Un fallo de lectura no justifica reemplazar el destino. Prueba los modos admitidos y la repetición con datos sintéticos.

### S-049

Comprobación: review

Separa cálculos de dominio y utilidades compartidas. Comprueba consumidores, dependencias reales, ausencia de ciclos e interfaces públicas. Evita valores de negocio fijos en módulos genéricos. Construye oráculos independientes de la implementación.
