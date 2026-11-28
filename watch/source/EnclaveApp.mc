// Enclave watch widget (task 25b). Once an hour a background service reads today's numbers on
// the watch (Collect.mc) and sends them to the Enclave phone app (Sync.mc). The glance shows
// only "Enclave: synced 08:12". Format: docs/GARMIN_WIDGET.md (version 1).
import Toybox.Application;
import Toybox.Background;
import Toybox.Lang;
import Toybox.System;
import Toybox.Time;
import Toybox.WatchUi;

(:glance, :background)
class EnclaveApp extends Application.AppBase {
    function initialize() {
        AppBase.initialize();
    }

    // the hourly wake-up for EnclaveService (the watch's own minimum is 5 minutes)
    function schedule() as Void {
        if (Background.getTemporalEventRegisteredTime() == null) {
            Background.registerForTemporalEvent(new Time.Duration(60 * 60));
        }
    }

    function getServiceDelegate() {
        return [new EnclaveService()];
    }

    function getGlanceView() {
        schedule();
        return [new EnclaveGlance()];
    }

    function getInitialView() {
        schedule();
        return [new EnclaveView()];
    }

    // EnclaveService finished: data is the "HH:MM" of a send the phone confirmed, or null
    function onBackgroundData(data) as Void {
        if (data instanceof String) {
            Application.Storage.setValue("synced", data);
        }
        WatchUi.requestUpdate();
    }
}

(:background)
class EnclaveService extends System.ServiceDelegate {
    function initialize() {
        ServiceDelegate.initialize();
    }

    function onTemporalEvent() as Void {
        Sync.send(method(:finished));
    }

    function finished(ok as Boolean) as Void {
        Background.exit(ok ? Collect.clock(Time.now()) : null);
    }
}
