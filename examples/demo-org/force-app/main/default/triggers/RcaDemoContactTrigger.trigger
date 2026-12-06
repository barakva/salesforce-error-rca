trigger RcaDemoContactTrigger on Contact (before insert) {
    RcaDemoContactHandler.stamp(Trigger.new);
}
