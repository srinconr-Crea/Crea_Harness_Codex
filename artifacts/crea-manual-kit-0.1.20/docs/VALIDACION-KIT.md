# Validación local del kit

Antes de personalizar ejecuta python -B scripts/crea/validar-kit.py --original --manifest. El manifiesto comprueba archivos del kit, no la autenticidad del editor.
Una vez configurado usa python -B scripts/crea/validar-kit.py sin comparar con el manifiesto de distribución. Verifica por separado política, entorno y pruebas seleccionadas.
Para desarrollar el kit ejecuta python -B -m pytest tests/crea. Las pruebas de producto del perfil opcional necesitan fuentes reales o fixtures sintéticos. El resultado local no acredita ejecución de Spark ni acceso al workspace.
