// Queues day summaries on the watch (a week at most, one per date) and sends them to the
// Enclave phone app with Communications.transmit (through Garmin Connect Mobile over
// Bluetooth). No web requests. If the phone is away the days stay queued for the next try.
import Toybox.Application;
import Toybox.Communications;
import Toybox.Lang;
import Toybox.Time;

(:background)
module Sync {
    const VERSION = 1;      // docs/GARMIN_WIDGET.md; keep equal to keystone/garmin_watch.py
    const KEEP_DAYS = 7;

    function send(done as Method) as Void {
        var days = remember(Collect.today());
        var payload = {
            "source" => "garmin-watch",
            "version" => VERSION,
            "device" => "fr165",
            "sent" => Collect.date(Time.now()) + "T" + Collect.clock(Time.now()) + ":00",
            "days" => days
        };
        Communications.transmit(payload, null, new SyncListener(done));
    }

    // today's summary replaces an older one for the same date
    function remember(day as Dictionary) as Array {
        var q = Application.Storage.getValue("queue");
        var out = [];
        if (q instanceof Array) {
            for (var i = 0; i < q.size(); i++) {
                if (q[i]["date"] != day["date"]) { out.add(q[i]); }
            }
        }
        out.add(day);
        if (out.size() > KEEP_DAYS) {
            out = out.slice(out.size() - KEEP_DAYS, null);
        }
        Application.Storage.setValue("queue", out);
        return out;
    }
}

(:background)
class SyncListener extends Communications.ConnectionListener {
    var _done as Method;

    function initialize(done as Method) {
        ConnectionListener.initialize();
        _done = done;
    }

    // the phone has them: empty the queue (today is collected again on the next run)
    function onComplete() as Void {
        Application.Storage.setValue("queue", []);
        _done.invoke(true);
    }

    function onError() as Void {
        _done.invoke(false);
    }
}
