public with sharing class RcaDemoContactHandler {
    public static void stamp(List<Contact> contacts) {
        Set<Id> accountIds = new Set<Id>();
        for (Contact c : contacts) { accountIds.add(c.AccountId); }
        Map<Id, Account> accounts = new Map<Id, Account>([SELECT Id, Name FROM Account WHERE Id IN :accountIds]);
        for (Contact c : contacts) {
            c.Description = 'Account: ' + accounts.get(c.AccountId).Name;
        }
    }
}
