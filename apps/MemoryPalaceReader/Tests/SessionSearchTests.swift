import Foundation

@main enum SessionSearchTests {
    static func main() async throws {
        let dir=FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at:dir,withIntermediateDirectories:false)
        defer{try? FileManager.default.removeItem(at:dir)}
        let file=dir.appendingPathComponent("snapshot.sqlite")
        try Data().write(to:file)
        let db=try TitleDB(file.path,write:true)
        for sql in [
            "CREATE TABLE catalogue_session(path TEXT,id TEXT,client TEXT,time REAL,available INTEGER)",
            "CREATE TABLE bodies(path TEXT,id TEXT,client TEXT,revision INTEGER,palace_title TEXT)",
            "CREATE TABLE messages(path TEXT,id TEXT,client TEXT,ord INTEGER,body TEXT,user INTEGER,time REAL)",
            """
            INSERT INTO catalogue_session VALUES
                ('/a','recent','codex',1000,1),('/b','older','claude-code',50,1),('/b','unavailable','codex',2000,0)
            """,
            """
            INSERT INTO bodies VALUES
                ('/a','recent','codex',1,''),('/b','older','claude-code',1,''),('/b','unavailable','codex',1,'')
            """,
            """
            INSERT INTO messages VALUES
                ('/a','recent','codex',0,'mixed 搜索: old',1,10),
                ('/a','recent','codex',1,'Ｍｉｘｅｄ 搜索: tied earlier',1,50),
                ('/a','recent','codex',2,'mixed 搜索: tied later',0,50),
                ('/a','recent','codex',3,'mixed 搜索: missing time',1,0),
                ('/a','recent','codex',4,'unrelated but recent',0,1000),
                ('/b','older','claude-code',0,'mixed 搜索: other conversation',1,40),
                ('/b','older','claude-code',1,'mixed 搜索: tied across conversations',1,50),
                ('/b','unavailable','codex',0,'mixed 搜索: excluded',1,2000)
            """,
        ]{try db.rows(sql){_ in}}

        let search=SessionSearch(file:file.path), query="mixed 搜索"
        let expected=["recent:2","recent:1","older:1","older:0","recent:0","recent:3"]
        func positions(_ hits:[MessageHit])->[String]{hits.map{"\($0.id.session.id):\($0.id.ordinal)"}}
        let hits=try await search.find(query)
        precondition(positions(hits)==expected && hits.map(\.time)==[50,50,50,40,10,0])
        precondition(hits[1].preview(query).filter{$0.1}.map{$0.0}==["Ｍｉｘｅｄ","搜索"])
        let cached=try await search.find(query)
        precondition(positions(cached)==expected)

        try db.rows("UPDATE messages SET time=80 WHERE id='older' AND ord=0"){_ in}
        try db.rows("UPDATE bodies SET revision=2 WHERE id='older'"){_ in}
        let updated=try await search.find(query)
        precondition(positions(updated)==["older:0"]+expected.filter{$0 != "older:0"} && updated.first?.time==80)
        print("Message search: cross-session chronology, stable ties, missing timestamps, highlighting, and cache refresh passed.")
    }
}
