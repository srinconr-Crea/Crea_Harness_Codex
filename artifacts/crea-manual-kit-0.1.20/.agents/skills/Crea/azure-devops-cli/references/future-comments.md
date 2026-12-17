# Publicación expresa de comentarios

Solo por solicitud explícita para la HU y texto concretos, ejecutar `azure-devops.py comment --config docs/proyecto.json --request <solicitud> --send-comment` proporcionando texto por stdin. El helper verifica el destino, reserva un recibo local antes de enviar y reconsulta tras una respuesta ambigua. No reenvía automáticamente. Un resultado `unconfirmed` requiere reconciliación humana antes de otra operación. Las credenciales no se registran en el recibo.
