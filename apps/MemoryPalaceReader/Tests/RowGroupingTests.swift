import Foundation

@main enum RowGroupingTests{
    @MainActor static func main(){
        var cal=Calendar(identifier:.gregorian)
        cal.timeZone=TimeZone(identifier:"Asia/Shanghai")!
        func day(_ n:Int)->Date{cal.date(from:DateComponents(year:2026,month:11,day:n))!}
        let thu=RowPeriods(now:day(26),calendar:cal)
        let examples:[(Int,RowBucket)]=[(26,.today),(25,.yesterday),(24,.week),(23,.week),(22,.lastWeek),(16,.lastWeek),(15,.older)]
        for (n,expected) in examples{
            precondition(thu.bucket(day(n).timeIntervalSince1970,pinned:false)==expected)
            precondition(thu.bucket(day(n).timeIntervalSince1970,pinned:true) == .pinned)
        }
        precondition(thu.bucket(0,pinned:false) == .older)
        let mon=RowPeriods(now:day(23),calendar:cal)
        precondition(mon.bucket(day(22).timeIntervalSince1970,pinned:false) == .yesterday)
        precondition(mon.bucket(day(21).timeIntervalSince1970,pinned:false) == .lastWeek)
        let suite="local.memorypalace.reader.tests.pins."+UUID().uuidString
        let d=UserDefaults(suiteName:suite)!
        defer{d.removePersistentDomain(forName:suite)}
        let a=ReaderPins(defaults:d);a.toggleProject("/A");a.toggleSession("same",in:"/A")
        let b=ReaderPins(defaults:d)
        precondition(b.projects==["/A"] && b.sessions==["/A":["same"]])
        b.toggleSession("same",in:"/B");b.toggleSession("same",in:"/A");b.toggleProject("/A")
        let c=ReaderPins(defaults:d)
        precondition(c.projects.isEmpty && c.sessions==["/B":["same"]])
        print("Week boundaries, pin precedence, project isolation and preference reload passed.")
    }
}
