# Production setup

The setup for manytask in a nutshell looks as the following:

* Self-hosted gitlab with students repo
* A database
* Server that hosts Manytask app, landing page and docs
* nginx-proxy resolving dns records to containers

---

### GitLab

The GitLab backend (`RMS=gitlab`) requires **GitLab 18.7 or later**. Starting with
18.7, the Planner role can read private Git repositories. At startup Manytask
checks the version via the authenticated GitLab API before initializing the
database. If the check fails, verify `GITLAB_URL`, `GITLAB_ADMIN_TOKEN` and API
connectivity. Upgrade older instances before starting this version of Manytask.
See [GitLab repository permissions](https://docs.gitlab.com/user/permissions/#project-repositories).

On enrollment Manytask grants **Planner** on the public repository and **Developer**
on the student's own fork. The public repository can have **Private** visibility
in GitLab. Students can fetch newly published tasks from it and use its shared
CI configuration. Give the grading runner its own pull-only credentials for
private images. A registry set to **Only Project Members** requires Reporter
or higher to pull with a personal account. The role applies to the student's
GitLab identity. Jobs can also use any registry credentials they inherit.

When upgrading an existing course, set its public repository's Container Registry
to **Only Project Members** if it hosts private images. Review the students'
effective project memberships in GitLab. Change previous direct student Reporter
grants to Planner and review higher or inherited grants at their source. Enrollment
preserves existing higher access, including staff roles.

When Manytask provisions a private teacher repository, it currently puts its
registry deploy token (`read_registry` and `write_registry`) in the course
group's `DOCKER_AUTH_CONFIG`. To keep these credentials out of student jobs,
scope the release credentials to the teacher project and configure registry
authentication for the grading runner separately.

1. Run self-hosted gitlab instance (separate server)  

2. Create admin (to create new users) gitlab account for manytask in [gitlab admin area -> users](https://gitlab.manytask.org/admin/users)


3. Create test gitlab oauth credentials in [gitlab admin area -> applications](https://gitlab.manytask.org/admin/applications/) with `api`, `sudo`, `profile` and `openid`  
   Or copy existed one save it to `.env` file to future use


### General

1. Find Virtual Machine/Server to host manytask instances with public static ip 
   *2 core (2k MHz), 8 Gb RAM, 100 Gb disk - sufficient for ~100 students*
   * Install docker and docker-compose
   * Install Poetry for local development and testing:
     ```shell
     curl -sSL https://install.python-poetry.org | python3 -
     ```


2. Set dns record to point at statis ip  
   Use can use `manytask.org`, if you use manytask infrastructure    
   the easiest way is to set wildcard `*.manytask.org`  
   (can be done by dns admin: @slon)
   

3. Setup forwarding of `smth.manytask.org` to your manytask container and get ssl certs  
   the easiest way is to use [nginx-proxy](https://github.com/nginx-proxy/nginx-proxy) for auto-forwarding and auto ssl certs generation   
   check сompose examples under `compose/` in the manytask repo


---


## New course 

Actions you need to take one-time to run a new course with the `manytask`.
  
Note: If access to some accounts is lost, then you need to refer to the Pre-setup section above and create new.


### General

You may have your private manytask server. See `Pre-Setup -> General`

TL;DR: 

1. Setup server 
2. Setup dns record 
3. Setup docker forwarding and auto-ssl 


### Gitlab

1. Create new oauth application in [gitlab admin area -> applications](https://gitlab.manytask.org/admin/applications/), save `client_id` and `client_secret`  
   (can be done by any of gitlab admin: @k4black, @slon, @vadim_mazaev, etc.)


2. Create new gitlab api token (to create users and repos) for admin account `ysda.service.manytask@gmail.com`/`manytask` (credentials: @k4black)


3. Create a group for your course. Add all course admins/lecturers to the group as admins  
   (for example: [python](https://gitlab.manytask.org/python/))

   In the CI-CD settings:
     * Disable "Auto DevOps"
     * Enable Shared-runners


---


## New course semester

The following steps you need to take **each semester** (each new course with new students setting up).

### Gitlab

You need a public repository and a group for the students' forks.
(Students' repos will be created by manytask automatically, but you should update `.env` file with repo and group names)


1. Create the public repository that students will fork. Choose **Private** visibility if only enrolled students should be able to read the assignments.
   Naming example: `python/public-[YEAR]-[fall/spring]`  

   * In the CI-CD settings:
     * Disable "Public pipelines" to hide private tests logs
     * Enable "Auto-cancel redundant, pending pipelines"
     * Disable "Auto DevOps"
     * Enable "Shared runners"
     * Enable "Group runners"

     (This settings will be copied when student fork the repo via manytask) 
    
    
2. Create private(!) group for students of this semester (for students not to see repositories of each other)   
   Naming example: `python/students-[spring/fall]-[YEAR]`


### Manytask deploy 

Finally, (almost) you need manytask instance itself

You should use official docker image, available at [docker hub](https://hub.docker.com/r/manytask/manytask)

Please refer to the [production documentation](02_production.md)


### Testing script 

In the future, you need to create a testing script to test students' solutions and actually push scores obtained to the manytask instance.  
You have the following options:
* Use [yandexdataschool/checker](https://github.com/yandexdataschool/checker) - python lib developed for checking students' assignments and manytask integration
* Write your own script following manytask api

Please refer to the [yandexdataschool/checker documentation](https://github.com/yandexdataschool/checker) for further information and tips in both cases.
