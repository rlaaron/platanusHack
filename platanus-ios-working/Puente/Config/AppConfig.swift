import Foundation

enum AppConfig {
    static var workerBaseURL: String {
        return "http://172.20.10.7:8787"
    }

    static var workerAPIKey: String {
        (Bundle.main.object(forInfoDictionaryKey: "PuenteWorkerAPIKey") as? String) ?? ""
    }

    /// myeyescantalk en el Mac (POST /command). Mismo host que el worker, puerto 8788.
    static var commandBaseURL: String {
        return "http://172.20.10.7:8788"
    }

    static var commandToken: String {
        (Bundle.main.object(forInfoDictionaryKey: "PuenteCommandToken") as? String) ?? ""
    }

    /// eyesstreelighttalk ws_bridge (YOLO cruce peatonal en LAN).
    static var crossingWSURL: String {
        return "ws://172.20.10.7:8765"
    }

    static let userMd =
        "Nombre: José Raúl. Idioma: es-MX. La lista de compra la arma el usuario por voz durante la sesión."
    static let memoryMd = "Usuario nuevo. Sin historial de visitas todavía."

    static func demoState() -> SessionState {
        SessionState(
            sessionId: "sesion-\(Int(Date().timeIntervalSince1970 * 1000))",
            usuarioId: "jose_raul",
            superId: "mi_super",
            visitaNumero: 1,
            listaCompra: [],
            itemsEnCarrito: [],
            pendingConfirm: false
        )
    }
}

private extension String {
    var nonEmpty: String? { isEmpty ? nil : self }
}
