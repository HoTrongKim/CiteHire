import os
from itertools import cycle
from sqlalchemy import create_engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

def reader(engine, Job):
    replicas = [create_engine(engine.url.set(host=h), connect_args={"connect_timeout": 2}, pool_pre_ping=True)
                for h in os.getenv("REPLICA_HOSTS", "").split(",") if h]
    rotation = cycle(replicas)
    def session(fresh: bool = False):
        if not fresh:
            for _ in replicas:
                with Session(next(rotation)) as db:
                    try:
                        db.scalar(select(Job.id).limit(1))
                    except SQLAlchemyError:
                        continue
                    yield db
                    return
        with Session(engine) as db:
            yield db
    return session

