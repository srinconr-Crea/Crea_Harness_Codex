# Contrato Gold personalizable

Estado: template
Revisión: 1

Completar con el responsable antes de activar; no hay KPIs, fórmulas o dimensiones de cliente
predefinidos en el kit genérico.

| Decisión necesaria | Qué precisar y qué evidencia conservar |
| --- | --- |
| Propósito | Consumo de negocio y dueño de cada definición; criterios aprobados. |
| Granularidad | Dimensiones, período y unidad de medida; reconciliación sintética. |
| Transformaciones permitidas | Agregación, joins y cálculos aprobados; conservación de semántica. |
| Identidad | Claves de agregados/objetos y tratamiento de dimensiones desconocidas. |
| Errores | Reconciliaciones fallidas, ausencia de datos y límites de publicación. |
| Conservación | Versiones de indicadores, historia y correcciones según política del proyecto. |

Convertir decisiones en reglas `PROY-GOLD-...` con condición, obligación, fundamento, evidencia,
comprobación y excepciones. Cambiar una fórmula para aprobar un resultado exige decisión de
alcance del responsable, nunca autoaprobación del Developer o Reviewer.


## Criterios propuestos para adoptar durante el setup

Declara el grano de cada hecho y la unicidad de dimensiones. Documenta claves sustitutas, miembros desconocidos, vigencia histórica y llegadas tardías. Verifica cardinalidad de joins, aditividad, reconciliación y permisos de consumo. Confirma destino y autorización antes de crear esquemas.


### G-009

Comprobación: review

Para cargas Delta define si corresponde carga inicial, completa o incremental. Especifica claves, marcas por fuente, empates, nulos, retrasos y recálculo de grupos afectados. Un fallo de lectura no justifica reemplazar el destino. Prueba los modos admitidos y la repetición con datos sintéticos.

### G-010

Comprobación: review

Separa cálculos de dominio y utilidades compartidas. Comprueba consumidores, dependencias reales, ausencia de ciclos e interfaces públicas. Evita valores de negocio fijos en módulos genéricos. Construye oráculos independientes de la implementación.
